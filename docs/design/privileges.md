# Privileges and snapshots

Read this before changing anything under `helper/`,
`data/org.opensuse.tumbleweedupdater.policy`, `privileged.py`, `snapshots.py` or
`snapshotsdialog.py`. Why the system-wide Flatpak and firmware steps go through
`run-update` is in [updating.md](updating.md).

## 1 Privilege model

`zypper dup --dry-run` requires root even for a dry run, so the GUI can never
compute the update list itself. That is `helper/check`'s job.

Elevation is `pkexec <helper>` matched to a custom polkit action by the
`org.freedesktop.policykit.exec.path` annotation in
`data/org.opensuse.tumbleweedupdater.policy`. `check` is passwordless for an
active local session (`<allow_active>yes</allow_active>`, it changes nothing on
the system beyond the status and speed-test files in `/run`); `run-update`,
`set-interval` and `snapshots` need admin auth (`auth_admin_keep`). `snapshots`
needs it even just to list, since `snapper list` itself refuses to run as a
normal user. `snapshots-manage` (rollback/delete) is plain `auth_admin` on
purpose: `_keep` caches the authorisation for minutes, and the cached listing
must not be reusable to destroy a snapshot. For the same reason the helpers
validate their own arguments (`check` against its own fixed list and
`dupargs.SOLVER_FLAGS`, `set-interval` against `intervals.py`, `run-update`
against `dupargs.py`, both snapshot helpers against `int()`): the `exec.path`
annotation pins the program, never its argv. `check` used to be the one helper
that changed a source without its own polkit action, putting back one an
interrupted `run-update` had left off; no helper switches a source off any more,
so nothing changes a source outside `helper/repos`.

`run-update --window` with `--remove=`, `--switch=` or `--keep=` carries out what the user
chose in the window, and `--remove=` is the one way `--force-resolution` reaches a real
update ([choices.md](choices.md), section 2.3). A program that rides the cached
authorisation of the update action could pass these options too. That gives it nothing
new: it holds the terminal of `run-update` and could already answer zypper's own question
there with the same result. The names have to be plain package names
(`clash.VALID_NAME`), and the helper refuses to start unless a dry run does exactly what
they say.

`snapshots-manage`, `repos` and `remove-unneeded` (see [cleanup.md](cleanup.md))
are plain `auth_admin`. For `repos` the
reason is the `check` action above: it costs an active local session no
authentication at all, so a source change must not be able to ride anything
cached. Reading the source list is not a helper at all: `zypper repos` works
unprivileged.

## 2 Root ownership of the helpers

`pkexec` refuses to run a helper that is not root-owned and not world-writable.
That means the `pkexec` paths only work after `make install`; from a bare
checkout the UI runs but "Check now" / "Update now" / "Snapshots…" will fail.
`paths.resolve_helper()` prefers the installed copy and falls back to `helper/`
for the UI-only case.

## 3 pkexec exit codes

pkexec's exit code does not say what went wrong. It exits 126 only for a
dismissed password window and 127 for everything else: a wrong password or a
password window that crashed ("Not authorized"), no agent in the session ("No
authentication agent found"), polkitd not running ("Error getting authority"),
and a program that is not there ("Cannot run program"). Only the last one is a
missing part of this app, and treating every 127 as one sent a user on a
half-upgraded laptop off to reinstall a package that was fine.
`privileged._explain_exit()` matches those stderr lines (`_PKEXEC_LINES`; pkexec
prints them untranslated, checked in polkit 127's binary), only for exit
126/127, and anything unmatched goes under details rather than defaulting to
`HELPER_MISSING`. pkexec is its own package on Tumbleweed, apart from `polkit`,
and nothing else requires it (only `gvfs-backends` recommends it), hence
`Requires: pkexec` in the spec and `PKEXEC_MISSING` when `QProcess` reports
`FailedToStart`.

## 4 Snapshots

`snapshots.py` is pure/stdlib-only (no Qt), parsing `snapper --jsonout list`
(which nests snapshots under the config name, e.g. `{"root": [...]}`, and uses
hyphenated keys like `pre-number`) and `snapper status <n1>..<n2>` (plain
`"<code> <path>"` lines; `status` has no JSON mode). The helpers are the only
way to reach it: even listing needs root, since `snapper list` refuses to run as
a normal user. Reading (`helper/snapshots`: list, status) and changing
(`helper/snapshots-manage`: rollback, delete) are deliberately two helpers under
two polkit actions (section 1). `snapshotsdialog.py` (Menu → Snapshots…) drives
both on demand via `PrivilegedRunner.run_snapshots()`/`snapshotsFinished`, which
routes to the right helper by the action word. There is no background polling or
status-file entry for this, unlike `check`.

The pre/post Btrfs snapshots around `zypper dup` itself are not taken here.
`zypper dup` triggers `snapper-zypp-plugin` for those. `helper/check` only
reports whether that plugin is installed; the window shows a warning banner if
it is not. Browsing/rolling back/deleting the resulting snapshots *is* handled
here, via `helper/snapshots` (see `snapshots.py` above).
