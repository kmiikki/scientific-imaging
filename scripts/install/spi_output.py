"""Human-readable lifecycle reporting shared by the Linux and Windows installers."""

import os
import re
import shutil
import sys
import time


def version_action(before, after):
    if not before or not after:
        return "Update"
    if before == after:
        return "Payload update"
    parts = [value.split(".") for value in (before, after)]
    if all(all(part.isascii() and part.isdecimal() for part in version) for version in parts):
        length = max(map(len, parts))
        old, new = [tuple(map(int, version)) + (0,) * (length - len(version)) for version in parts]
        if old != new:
            return "Upgrade" if old < new else "Downgrade"
    return "Update"


def version_label(version, *, present=True):
    return version or ("Unknown" if present else "-")


def lifecycle_summary(action, before, after, rows, *, plan, verbose=False, source=None, errors=0):
    print(f"\nScientific Imaging {action.title()}" + (" Plan" if plan else ""))
    print(f"{before} -> {after}")
    if source and source != after:
        print(f"Source version: {source}")
    print()
    grouped = {"Migrate layout", "Shared components"}
    visible = [row for row in rows if verbose or row["action"] not in grouped | {"Keep"}]
    if visible:
        headings = ("Application", "Installed" if plan else "Previous", "Target" if plan else "Current", "Action")
        records = [headings, *((row["name"], row["before"], row["after"], row["action"]) for row in visible)]
        name, old, new = (max(map(len, column)) for column in zip(*(record[:3] for record in records)))
        for index, (app, previous, current, operation) in enumerate(records):
            reason = visible[index - 1].get('reason') if index else None
            print(f"{app:<{name}}  {previous:<{old}}  {current:<{new}}  {operation}"
                  + (f'  ({reason})' if reason else ''))
    if components := sorted({name.replace('-', ' ') for row in rows for name in row.get('shared_components', ())}):
        print(f"Shared components changed ({len(components)}): {', '.join(components)}")
    warnings = {}
    for row in rows:
        for detail in row.get("warnings", ()):
            warnings.setdefault(detail, []).append(row["name"])
    if warnings:
        print()
        for detail, applications in warnings.items():
            names = ", ".join(applications if verbose else applications[:3])
            if not verbose and len(applications) > 3:
                names += f" and {len(applications) - 3} others"
            print(f"  {names}: {detail}")
    if verbose and visible:
        print()
        for row in visible:
            print(f"  {row['action'].upper()} {row['name']}")
            for detail in row.get("details", ()):
                print(f"    {detail}")
    counts = {name: sum(row["action"] == name for row in rows)
              for name in ("Install", "Keep", "Repair", "Rebuild", "Reinstall", "Remove",
                           "Check at apply", "Skipped", "Blocked", "Error", *sorted(grouped))}
    updates = len(rows) - sum(counts.values())
    print()
    print(f"Applications checked: {len(rows)}")
    if action == "update" or updates:
        print(f"{'To be updated' if plan else 'Updated'}: {updates}")
    for key, proposed, applied in (
        ("Install", "To be installed", "Installed"), ("Repair", "To be repaired", "Repaired"),
        ("Rebuild", "To be rebuilt", "Rebuilt"), ("Reinstall", "To be reinstalled", "Reinstalled"),
        ("Remove", "To be removed", "Removed"), ("Check at apply", "To verify at apply", "Pending verification"),
        ("Migrate layout", "To migrate to compact manifests", "Migrated to compact manifests"),
        ("Shared components", "To refresh for shared components", "Refreshed for shared components"),
        ("Skipped", "Skipped", "Skipped"), ("Blocked", "Blocked", "Blocked"),
    ):
        if counts[key]:
            print(f"{proposed if plan else applied}: {counts[key]}")
    print(f"Unchanged: {counts['Keep']}")
    print(f"Errors: {counts['Error'] + errors}")


class Progress:
    """Keep terminal progress on one line and redirected logs readable."""

    def __init__(self, *, verbose=False, json_output=False):
        self.verbose = verbose
        self.inline = (sys.stdout.isatty() and sys.stderr.isatty() and not verbose and not json_output
                       and os.environ.get("TERM") != "dumb")
        self.last = None
        self.width = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.clear()

    def clear(self):
        if self.width:
            print("\r" + " " * self.width + "\r", end="", file=sys.stderr, flush=True)
            self.width = 0

    def message(self, message):
        self.clear()
        print(message, file=sys.stderr, flush=True)

    def update(self, message):
        now = time.monotonic()
        if self.verbose or self.last is None or now - self.last >= (0.25 if self.inline else 5):
            self.last = now
            if self.inline:
                columns = shutil.get_terminal_size().columns
                message = message[:max(1, columns - 1)]
                print("\r" + message.ljust(self.width), end="", file=sys.stderr, flush=True)
                self.width = len(message)
            else:
                self.message(message)
