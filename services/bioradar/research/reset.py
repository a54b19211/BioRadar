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
"""

import argparse
import json
import sys

from sqlalchemy import delete, func, select, update

from bioradar import db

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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="清雷达的信号、卡和游标（M40-R5）")
    parser.add_argument("--confirm", action="store_true", help="真删")
    parser.add_argument("--dry-run", action="store_true", help="只数不删")
    args = parser.parse_args(argv)
    if not (args.confirm or args.dry_run):
        print(json.dumps({"error": "refused: give --dry-run or --confirm"}))
        return 2
    print(json.dumps(reset(dry_run=args.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
