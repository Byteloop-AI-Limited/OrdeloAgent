---
name: zip-transfer
description: Package or restore OrdeloAgent, restaurant-agents, and restaurant-frontend across Bloop machines. Use for Bloop ZIPs, tracked or commit snapshots, uncommitted deltas, or a bulk project refresh.
---

# Bloop zip transfer

Run these commands from the destination or source **Bloop root**, which holds the project folders. Resolve the actual root on this machine. The usual source is `/Users/basavaraj/bloop`, with ZIPs in its `zips/` folder. The helper uses local Git and Python 3.9+.

```sh
transfer=OrdeloAgent/.agents/skills/zip-transfer/scripts/zip_transfer.py
```

## Create an archive

| Transfer needed | Command | Contents |
| --- | --- | --- |
| Tracked working tree | `python3 "$transfer" zip` | Current on-disk contents of Git-tracked paths. Includes edits to tracked files. |
| Exact commit snapshot | `python3 "$transfer" zip --commit <commit-id>` | Tracked blobs from that commit. Working-tree and staged edits are irrelevant. |
| Uncommitted delta | `python3 "$transfer" zip --mode uncommitted` | Current staged and unstaged changes relative to HEAD, plus non-ignored untracked files and a list of deleted tracked paths. |
| Git-visible working snapshot | `python3 "$transfer" zip --mode visible` | Tracked files and non-ignored untracked files, like the original Bloop project zip script. |

Exports default to all three projects. Limit scope with `--projects OrdeloAgent` or any explicit list of the supported names. With separate checkouts, export a historical commit per project if their hashes differ. Use `--output <path.zip>` to override the timestamped name in `zips/`. The format preserves executable bits and in-project relative symlinks. It transfers file contents as seen in the working tree, without recreating the staging split or Git history.

The helper excludes Git metadata, dependency/build folders, non-template env files and common credential filenames even if tracked. It then validates the final ZIP. Check the selected paths for project-specific secret filenames when needed. Filename filtering cannot establish whether an otherwise ordinary tracked file contains secrets.

For legacy per-project visible ZIPs, the existing [zip_project.sh](../../../../restaurant-agents/scripts/zip_project.sh) still works from the Bloop root. Its format has no deletion list or snapshot manifest. Before using it, review the Git-visible filenames and verify the resulting member list for `.git`, `node_modules`, `.venv`, `.next`, env files and credentials.

```sh
for project in OrdeloAgent restaurant-agents restaurant-frontend; do
  bash restaurant-agents/scripts/zip_project.sh -o "$PWD/zips" "$PWD/$project"
done
```

## Inspect before restoring

Find the supplied attachment or list ZIPs in the local `zips/` folder. Use its name to locate it and its inventory to identify the projects and kind of transfer. Read-only inspection is also sufficient when the user only asks what is inside.

```sh
python3 "$transfer" inspect /path/to/archive.zip
```

Compare any recorded source base with the intended destination branch. A delta overlays the listed files and applies listed deletions to the current branch. It does not merge divergent edits. A legacy ZIP without a manifest is an overlay with no deletion information, even if its filename names a commit. Select archives explicitly if several candidates cover the same paths.

## Apply a delta (default)

```sh
python3 "$transfer" unzip /path/to/delta.zip
```

Review the affected projects and their Git status. The helper detects the owning Git root for each project. It validates the ZIPs, then commits pre-existing staged, unstaged and non-ignored untracked work in the affected projects. If Bloop owns the projects in a single parent repository, it checkpoints just those project paths together. Existing staging outside those paths stays outside the commit. It then applies the files and deletions without staging or committing the imported changes. Inspect `git status --short` and `git diff` in each owning repository.

## Full refresh (explicit)

```sh
python3 "$transfer" unzip /path/to/full-a.zip /path/to/full-b.zip --full-refresh
```

Use complete snapshots from `zip --commit`, `zip --mode tracked`, or `zip --mode visible`, one per affected project. This mode requires Git at the Bloop root. It rejects nested Git metadata, delta archives and manifestless archives. Re-export older full snapshots in the new format before replacing folders.

After validation and the pre-import Git checkpoint, the helper moves the affected project folders to a backup beside Bloop, replaces them in bulk, then commits the refreshed project paths in the parent repository. Ignored local files remain in that backup. Record its path and the resulting commit SHA. Keep the backup until the refresh is verified.

If a command fails, inspect Git status before rerunning. A checkpoint can already exist even when the import fails. If replacement succeeds and the final commit fails, the old folders are still in the printed backup and the refreshed files are available for review and commit.
