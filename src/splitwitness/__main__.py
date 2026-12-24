import argparse
import json
import sys

from .core import AuditError, Limits, audit
from .memberships import audit_memberships


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Audit fixed split assignments against declared co-location links."
    )
    parser.add_argument("records", help="UTF-8 CSV with exact header id,split")
    parser.add_argument("links", help="CSV: left_id,right_id,relation")
    parser.add_argument(
        "--memberships",
        action="store_true",
        help="Interpret second input as record_id,namespace,group_id; require all records covered",
    )
    parser.add_argument(
        "--inspect-link",
        type=int,
        metavar="RECORD",
        help="Explain one explicit link by logical CSV record number (header is 1)",
    )
    parser.add_argument("--examples", type=int, default=0)
    parser.add_argument("--max-witness-edges", type=int, default=20)
    for name, value in vars(Limits()).items():
        parser.add_argument("--" + name.replace("_", "-"), type=int, default=value)
    args = parser.parse_args(argv)
    try:
        limits = Limits(**{name: getattr(args, name) for name in vars(Limits())})
        if args.memberships and args.inspect_link is not None:
            raise AuditError("--inspect-link is available only with explicit links")
        auditor = audit_memberships if args.memberships else audit
        inspection = (
            {} if args.inspect_link is None else {"inspect_link": args.inspect_link}
        )
        report = auditor(
            args.records,
            args.links,
            examples=args.examples,
            max_witness_edges=args.max_witness_edges,
            limits=limits,
            **inspection,
        )
        output = json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    except AuditError as exc:
        # AuditError messages contain only static labels and record numbers.
        print(f"splitwitness: audit incomplete; {exc}", file=sys.stderr)
        return 2
    except MemoryError:
        print("splitwitness: audit incomplete; memory exhausted", file=sys.stderr)
        return 2
    try:
        sys.stdout.write(output)
    except BrokenPipeError:
        return 2
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
