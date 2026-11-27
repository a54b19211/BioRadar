"""M40-R5 清雷达：删光信号和卡，游标置 0，让清库后的 Fabric 变化流序号从头排时雷达不会读乱。

    scripts/radar.sh run bioradar.research.reset --dry-run     只数不删
    scripts/radar.sh run bioradar.research.reset --confirm     真删

删光五张表的行：insight_signals、insight_cards、insight_signal_history、card_marks、insight_runs（先删引用别的表的，再删信号）。
游标置 0：insight_cursors 的全部行（value），monitor_cursors 的全部行（after_seq）。
旧游标指的是清库前的序号，不置 0 的话，清库后雷达会一直以为"没有新东西"。不动：用户、规则文件、别的表。
一个事务做完，中途出错全部回滚。--dry-run 在前：同时给了 --confirm 也只数不删。
不带 --confirm 也不带 --dry-run：拒绝（退出码 2，什么都不碰）。
最后一行 JSON：{"dry_run", "deleted": {表名: 行数}, "cursors_reset": n}；
dry_run 时 deleted 是"会删的行数"，cursors_reset 是"会置 0 的游标行数"。

M41-R6 游标放到末尾（重采读完以后执行一次）：
    scripts/radar.sh run bioradar.research.reset --cursors-to-head [--dry-run]
把 insight_cursors 的 s1 和 monitor_cursors 每个真实来源（is_demo 为假）的 after_seq，
设成 Fabric 变化流里那个来源此刻最大的序号（s1 对应 clinicaltrials；还没有版本的来源 Fabric 报 0，就设 0）。
意思是：重采进来的这一批是底，不检测。先把每个来源的末尾序号都取到、再在一个事务里一起写；
Fabric 取不到任何一个：什么都不写，最后一行 {"error": ...}，退出码 1。
最后一行 JSON：{"dry_run", "insight_cursors": {名字: 值}, "monitor_cursors": {来源: 值}}。
--dry-run 只取、只打印，不写。不能和 --confirm 一起给。
"""

import argparse
import json
import sys

import httpx
from sqlalchemy import delete, func, select, update

from bioradar import db
from bioradar.adapters.fabric import Fabric, FabricError
from bioradar.config import settings
from bioradar.research import detectors

# 删的先后：card_marks、insight_signal_history、insight_cards 都指向 insight_signals，
# 先删它们
TABLES = (db.CardMark, db.InsightSignalHistory, db.InsightCard, db.InsightRun, db.InsightSignal)
CURSORS = ((db.InsightCursor, "value"), (db.Cursor, "after_seq"))


def count(session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def reset(dry_run: bool) -> dict:
    """数（dry_run）或删光五张表、游标置 0；返回最后一行要打印的东西。"""
    with db.session() as s:
        if dry_run:
            deleted = {model.__tablename__: count(s, model) for model in TABLES}
            cursors = sum(count(s, model) for model, _column in CURSORS)
        else:
            deleted = {model.__tablename__: s.execute(delete(model)).rowcount for model in TABLES}
            cursors = sum(s.execute(update(model).values({column: 0})).rowcount for model, column in CURSORS)
    return {"dry_run": dry_run, "deleted": dict(sorted(deleted.items())), "cursors_reset": cursors}


def cursors_to_head(dry_run: bool, fabric=None) -> dict:
    """游标放到末尾（M41-R6）：返回最后一行要打印的东西。
    fabric 取不到末尾序号时抛 FabricError / httpx.HTTPError，那时一行都没写。"""
    fabric = fabric or Fabric(settings())
    with db.session() as s:
        real = select(db.Cursor).where(db.Cursor.is_demo.is_(False)).order_by(db.Cursor.source)
        rows = list(s.scalars(real))
    sources = sorted({row.source for row in rows} | {detectors.SOURCE})
    heads = {source: fabric.head(source, is_demo=False) for source in sources}
    if not dry_run:
        with db.session() as s:  # 一个事务一起写
            for row in rows:
                s.get(db.Cursor, (row.source, False)).after_seq = heads[row.source]
            s1 = s.get(db.InsightCursor, "s1")
            if s1 is None:
                s1 = db.InsightCursor(name="s1", value=0)
                s.add(s1)
            s1.value = heads[detectors.SOURCE]
    return {"dry_run": dry_run, "insight_cursors": {"s1": heads[detectors.SOURCE]},
            "monitor_cursors": {row.source: heads[row.source] for row in rows}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="清雷达的信号、卡和游标（M40-R5）；游标放到末尾（M41-R6）")
    parser.add_argument("--confirm", action="store_true", help="真删")
    parser.add_argument("--dry-run", action="store_true", help="只数不删")
    parser.add_argument("--cursors-to-head", action="store_true", help="游标放到 Fabric 变化流此刻的末尾")
    args = parser.parse_args(argv)
    if args.cursors_to_head:
        if args.confirm:
            print(json.dumps({"error": "refused: --cursors-to-head does not go with --confirm"}))
            return 2
        try:
            print(json.dumps(cursors_to_head(dry_run=args.dry_run)))
        except (FabricError, httpx.HTTPError) as exc:  # 取不到 Fabric 的末尾序号：没写任何游标
            kind = getattr(exc, "code", type(exc).__name__)
            print(json.dumps({"error": "fabric_head_unavailable", "kind": kind}))
            return 1
        return 0
    if not (args.confirm or args.dry_run):
        print(json.dumps({"error": "refused: give --dry-run or --confirm"}))
        return 2
    print(json.dumps(reset(dry_run=args.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
