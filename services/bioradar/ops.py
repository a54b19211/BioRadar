"""Process entry points:
python -m bioradar.ops worker    RQ worker that runs analyses
python -m bioradar.ops monitor   live monitoring loop (BIORADAR_MONITOR_ENABLED=true) plus recovery
python -m bioradar.ops select-display --cutoff T1
                                 prints, as JSON, the group the first judgment is about and every group
                                 visible at T1 (research/groups.select_display); reads, writes nothing
python -m bioradar.ops import-accounts LIST.csv [--out-dir DIR] [--ask-credential]
                                 makes the groups and accounts of a list (account, role, group), gives each new
                                 account a one-time credential into a mode 600 file (default ~/bioradar-accounts/),
                                 prints only counts; an account that exists is left alone
python -m bioradar.ops set-credential ACCOUNT [--must-change] [--allow-short]
                                 asks twice (no echo) for a new credential of an existing account, at least 10
                                 characters; ends its older sessions, clears the lock; prints only the account name
python -m bioradar.ops retriage [--source S] [--since T] [--until T] [--limit N]
                                 asks the triage model about the observations no model judged (relevance
                                 null) and writes the answer to them (research/triage.retriage); real data"""

import argparse
import json
import logging
import sys
import time
from datetime import datetime

from bioradar import db, guard, jobs
from bioradar.adapters.fabric import OPERATIONAL, Fabric
from bioradar.config import settings
from bioradar.research import analyses, groups, monitor, triage
from bioradar.research.leader import Leader

log = logging.getLogger("bioradar")


def worker():
    jobs.worker(settings()).work(with_scheduler=False)


def monitor_round(leader, s=None) -> bool:
    """One round of the monitor, only while this process is the leader (research.leader); False when another
    monitor process is."""
    s = s or settings()
    if not leader.acquire():
        log.info("monitor: another process holds the monitor lock, this round is skipped")
        return False
    with guard.holding(
        leader.assert_held
    ):  # a dropped lock connection stops the round at its next send or write
        if s.monitor_enabled:
            log.info("monitor %s", monitor.tick(is_demo=False))
        recovered = analyses.recover()
        if recovered:
            log.info("re-queued %s analyses", recovered)
    return True


def monitor_loop():
    s = settings()
    leader = Leader()
    try:
        while True:
            try:
                monitor_round(leader, s)
            except Exception:  # keep the loop alive; the next round retries
                log.exception("monitor round failed")
            time.sleep(s.monitor_seconds)
    finally:
        leader.release()


def moment(text: str) -> datetime:
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        found = None
    if found is None or found.tzinfo is None:
        raise argparse.ArgumentTypeError("an ISO 8601 time with a time zone, such as 2026-11-10T06:00:00Z")
    return found


def select_display(argv) -> None:
    """Print the selection of the display group as of --cutoff. The versions of the configured Fabric
    backfill runs are background; a run whose receipt cannot be read is listed in the coverage, and the
    outcome is then unverified. The coverage also holds the cutoff day's leads with the gaps Fabric's reads of
    its windows left, read in the mode the first judgment is submitted in (operational replay)."""
    parser = argparse.ArgumentParser(prog="bioradar.ops select-display")
    parser.add_argument("--cutoff", type=moment, required=True)
    cutoff = parser.parse_args(argv).cutoff
    s = settings()
    fabric = Fabric(s)
    background, unread = fabric.background_version_ids(s.backfill_run_ids)
    with db.session() as session:
        found = groups.for_selection(
            session, s, is_demo=False, cutoff=cutoff, background=background, unread=unread
        )
    groups.cover_leads(
        found["selection"]["coverage"]["leads"], fabric, is_demo=False, mode=OPERATIONAL, cutoff=cutoff
    )
    sys.stdout.write(json.dumps(found, ensure_ascii=False, sort_keys=True) + "\n")


def import_accounts(argv) -> None:
    from pathlib import Path

    from bioradar import accounts_import

    parser = argparse.ArgumentParser(prog="bioradar.ops import-accounts")
    parser.add_argument("list", help="CSV: account name, role (student|teacher|admin), group name")
    parser.add_argument("--out-dir", default=str(accounts_import.DEFAULT_DIR))
    parser.add_argument(
        "--ask-credential",
        action="store_true",
        help="ask twice (no echo) for one shared initial credential for every new account; no file is written",
    )
    arguments = parser.parse_args(argv)
    shared = None
    if arguments.ask_credential:
        import getpass

        shared = getpass.getpass("统一初始口令：")
        if not shared or shared != getpass.getpass("再输一遍："):
            sys.exit("两次输入不一致或为空，没有建任何账号")
    try:
        done = accounts_import.import_accounts(arguments.list, Path(arguments.out_dir), shared=shared)
    except accounts_import.BadList as exc:
        sys.exit(f"名单有问题，没有建任何账号：{exc}")
    if shared is not None:
        sys.stdout.write(f"新建 {done['made']} 个、已存在跳过 {done['kept']} 个\n")
        return
    sys.stdout.write(
        f"新建账号 {done['made']} 个、新建组 {done['groups_made']} 个，已有账号 {done['kept']} 个未动。"
        + (f"初始口令在 {done['file']}（权限 600）。\n" if done["file"] else "没有新账号，没写口令文件。\n")
    )


def set_credential_command(argv) -> None:
    from bioradar import set_credential

    parser = argparse.ArgumentParser(prog="bioradar.ops set-credential")
    parser.add_argument("account")
    parser.add_argument(
        "--must-change", action="store_true", help="the account must change it at the next sign-in"
    )
    parser.add_argument("--allow-short", action="store_true", help="no minimum length (default 10)")
    arguments = parser.parse_args(argv)
    set_credential.run(arguments.account, arguments.must_change, allow_short=arguments.allow_short)


def export_card_drugs(argv) -> None:
    from pathlib import Path

    from bioradar import card_drugs
    from bioradar.adapters.atlas import Atlas

    parser = argparse.ArgumentParser(prog="bioradar.ops export-card-drugs")
    parser.add_argument("--out", default=str(card_drugs.DEFAULT_OUT))
    arguments = parser.parse_args(argv)
    got = card_drugs.collect(Atlas(settings()))
    card_drugs.write(got["drugs"], Path(arguments.out))
    sys.stdout.write(
        f"写了 {len(got['drugs'])} 个药到 {arguments.out}；看了 {got['signals']} 个信号"
        f"（试验 {got['trial']}、药 {got['drug']}、监管名单 {got['regulatory']}），{got['skipped']} 个没取到药。\n"
    )


def retriage(argv) -> None:
    """Judge again, with the triage model, the observations of real data that no model judged (the old leads
    of a database from before leads were triaged among them), and print the counts as JSON. A call does at
    most --limit of them, oldest first; run it again for the rest."""
    parser = argparse.ArgumentParser(prog="bioradar.ops retriage")
    parser.add_argument("--source")
    parser.add_argument("--since", type=moment)
    parser.add_argument("--until", type=moment)
    parser.add_argument("--limit", type=int, default=500)
    arguments = parser.parse_args(argv)
    s = settings()
    counts = triage.retriage(
        s,
        Fabric(s),
        is_demo=False,
        source=arguments.source,
        since=arguments.since,
        until=arguments.until,
        limit=arguments.limit,
    )
    sys.stdout.write(json.dumps(counts, ensure_ascii=False, sort_keys=True) + "\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    command, *arguments = sys.argv[1:]
    if command == "select-display":
        select_display(arguments)
    elif command == "import-accounts":
        import_accounts(arguments)
    elif command == "set-credential":
        set_credential_command(arguments)
    elif command == "export-card-drugs":
        export_card_drugs(arguments)
    elif command == "retriage":
        retriage(arguments)
    else:
        {"worker": worker, "monitor": monitor_loop}[command]()
