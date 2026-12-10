# Scientific Imaging 1.2.2 installer benchmarks

## Raspberry Pi 5 microSD

The same physical Pi 5 ran both versions on card tr2. The disposable source
and installation prefixes were on the card's ext4 filesystem. Both fresh
installs selected the 74 supported Python applications, excluding optional
native cam-preview and package downloads. Times are external wall times.

| Operation | Baseline installer 1.2.1 | Installer 1.2.2 |
|---|---:|---:|
| Fresh install plan | 9.052 s | 8.440 s |
| Fresh deployment | 113.001 s | 89.200 s |
| Changed Update All | 198.701 s, reverse direction | 107.918 s, forward direction |
| No-change Update All | 42.482 s | 10.770 s |
| Repeat no-change Update All | — | 10.795 s |
| Changed single-app update | 3.641 s, reverse direction | 2.454 s, forward direction |
| Remove one app | 0.672 s | 0.446 s |
| Installed library allocation | 389,368 KiB | 25,360 KiB |
| Allocation counting every linked path | 389,368 KiB | 392,312 KiB |
| Duplicated file content across distinct inodes | 315,998,544 B | 737,992 B |

The changed updates processed 74 applications, first from the baseline to
the candidate and then from the candidate to the baseline. The single-app
update used Raspberry Pi Timelapse. The forward and reverse runs wrote
different payloads and used filesystem caches in different states. A short
camera descriptor diagnostic also ran during part of the reverse all-app
change. Compare these numbers as directional engineering measurements.
The no-change measurements used the same target before and after the
forward update and reported 74 KEEP each. Repeated removal of the already
removed app returned the existing not-managed error without a write.
Diagnostics verified the remaining Camera RPi after removing the shared
Timelapse payload. The preferred five-second physical no-change target was
not reached. The changed single-app target of three seconds was reached.
The duplication figure uses SHA-256 across the same 74 applications after
the removal/restore check, including the final USB Light Edition patch.
The 1.2.2 payload contains 328,910,040 logical bytes across paths and
10,376,996 bytes across unique file inodes, before filesystem allocation.

## Niobium installer fixture

Both installer revisions processed the same 76 generic catalog entries and
full common file layout on Niobium. Each executable entry used a synthetic
Python body of the original byte size with a standard library import. The
fixture used system Python in place of application environments and excluded
Cam-imgcheck, native preview, USB Full's SDK build and package downloads.
Both source and deployment target were on tmpfs. Numbers are from one run of
each stage per installer revision.

| Operation | 1.2.1 | 1.2.2 |
|---|---:|---:|
| Fresh deployment | 49.857 s | 43.171 s |
| Update All with a changed common file | 75.327 s | 53.458 s |
| No-change Update All with cProfile enabled | 13.154 s | 1.211 s |
| Repeated no-change Update All | 12.549 s | 0.445 s |
| Single changed application | 1.054 s | 0.715 s |
| Fresh installation plan | 0.227 s | 0.143 s |
| Remove one application | 0.202 s | 0.119 s |
| Remove remaining managed applications | 12.557 s | 8.569 s |
| Fresh payload bytes across release paths, counting every path | 338,272,565 B | 338,272,565 B |
| Fresh payload bytes across unique file inodes | 338,272,565 B | 9,450,786 B |
| Shared paths beyond the first name for each inode | 0 | 26,252 |

The baseline no-change profile made 155 subprocess calls and spent 11.6 s
waiting for the shell payload engine. The revised operation launched two
subprocesses for the workspace filesystem check and Python import check.
Installed path, permission, ownership and checksum checks stayed in process.
The profile attributed 0.424 s to installed tree validation. The change
avoided 328,821,779 repeated payload bytes in the fixture. The inode figure
counts file data and excludes directory, allocation and filesystem overhead.

Lifecycle regressions exercised rollback after a staged publish signal and
an injected update failure. A shared-file test installed two releases,
updated one independently and confirmed that removing it left the other's
content intact. Run the package-free installer suite from the checkout root.

```sh
/usr/bin/python3 -B -m unittest discover -s scripts/install/tests -v
```

For comparison on Raspberry Pi, select two reviewed source checkouts and a
private, empty target below a trusted directory on the microSD filesystem.
Observe the target filesystem with `findmnt -T "$target_parent"`. Use matching
environments and the same catalog selection throughout. First run the old
fresh plan and install and repeat the old update to obtain a no-change
measurement. Run the new update against that target for the changed-update
measurement, then repeat for no-change. Use a second empty prefix for the
new fresh plan and install. Before removing either target, inspect
`du -sh "$target/lib"` and `du -shl "$target/lib"` to distinguish allocation
with and without counting every hard-link path. Record package downloads
and native compilation separately. Use the same reviewed targets for
diagnosis, single-application activity and removal.
