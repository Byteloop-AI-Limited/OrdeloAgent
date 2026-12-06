#!/usr/bin/env python3
"""Export and restore Git-selected Bloop project files."""
import argparse
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

PROJECTS = ("OrdeloAgent", "restaurant-agents", "restaurant-frontend")
MANIFEST = ".zip-transfer.json"
EXCLUDED = {".git", "node_modules", ".venv", ".next", "__pycache__", ".DS_Store"}


def git(repo, *args, input_data=None):
    return subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(repo), *args],
        input=input_data, check=True, stdout=subprocess.PIPE,
    ).stdout


def names(data):
    return {os.fsdecode(name) for name in data.split(b"\0") if name}


def layout(root, project):
    folder = root / project
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError(f"Expected a project directory: {folder}")
    candidate = folder if folder.is_dir() else root
    repo = Path(os.fsdecode(git(candidate, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    if repo not in (root, folder):
        raise ValueError(f"Unexpected Git root for {folder}: {repo}")
    return repo, project + "/" if repo == root else ""


def forbidden(parts):
    return any(
        part.lower() in EXCLUDED
        or (
            part.lower().startswith((".env", "env."))
            and not part.lower().endswith((".example", ".sample", ".template"))
        )
        or re.fullmatch(r"id_(rsa|dsa|ecdsa|ed25519)|.*\.(pem|key|p12|pfx)|(?:service.?account|credentials|secrets).*\.json", part.lower())
        for part in parts
    )


def project_path(name):
    path = PurePosixPath(name)
    if (
        len(path.parts) < 2 or path.parts[0] not in PROJECTS
        or "\\" in name or path.as_posix() != name
        or ".." in path.parts or any(ord(char) < 32 for char in name)
        or forbidden(path.parts)
    ):
        raise ValueError(f"Disallowed archive path: {name!r}")
    return path


def safe_link(name, data):
    target = os.fsdecode(data)
    project = project_path(name).parts[0]
    resolved = PurePosixPath(posixpath.normpath(posixpath.join(posixpath.dirname(name), target)))
    if (
        not target or target.startswith("/") or "\\" in target
        or any(ord(char) < 32 for char in target)
        or not resolved.parts or resolved.parts[0] != project or forbidden(resolved.parts)
    ):
        raise ValueError(f"Unsafe symbolic link: {name}")
    return target


def tree(repo, revision, prefix):
    result = {}
    for entry in git(repo, "ls-tree", "-rz", revision, "--", prefix or ".").split(b"\0"):
        if entry:
            header, path = entry.split(b"\t", 1)
            mode, _, oid = header.decode().split()
            result[os.fsdecode(path)] = (mode, oid)
    return result


def check_git_state(repo):
    for state in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        location = os.fsdecode(git(repo, "rev-parse", "--git-path", state).rstrip(b"\n"))
        if (repo / location).exists():
            raise ValueError(f"Finish the Git operation in {repo} ({state}) first.")
    if git(repo, "ls-files", "-u"):
        raise ValueError(f"Resolve unmerged paths in {repo} first.")


def export(root, args):
    projects = args.projects or PROJECTS
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    mode = "commit" if args.commit else args.mode
    destination = (args.output or root / "zips" / f"bloop-{mode}-{timestamp}.zip").resolve()
    if any((root / project) in destination.parents for project in projects):
        raise ValueError("Put the archive outside the projects being exported.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = {"version": 1, "mode": mode, "projects": list(projects), "revisions": {}, "deleted": []}
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        archive = Path(tmp) / "export.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
            for project in projects:
                repo, prefix = layout(root, project)
                revision = git(repo, "rev-parse", "--verify", f"{args.commit or 'HEAD'}^{{commit}}").decode().strip()
                manifest["revisions"][project] = revision
                committed = tree(repo, revision, prefix)
                if mode == "commit":
                    selected = set(committed)
                else:
                    check_git_state(repo)
                    tracked = names(git(repo, "ls-files", "-z", "--cached", "--", prefix or "."))
                    untracked = names(git(repo, "ls-files", "-z", "--others", "--exclude-standard", "--", prefix or "."))
                    if mode == "uncommitted":
                        changed = names(git(repo, "diff", "--name-only", "-z", "HEAD", "--", prefix or "."))
                        selected = changed | untracked
                    else:
                        selected = tracked | (untracked if mode == "visible" else set())
                for relative in sorted(selected):
                    name = relative if prefix else f"{project}/{relative}"
                    if forbidden(PurePosixPath(name).parts):
                        print(f"Excluded: {name}", file=sys.stderr)
                        continue
                    project_path(name)
                    if mode == "commit":
                        file_mode, oid = committed[relative]
                        if file_mode not in {"100644", "100755", "120000"}:
                            raise ValueError(f"Unsupported Git object at {name}: {file_mode}")
                        info = ZipInfo(name)
                        info.create_system = 3
                        info.external_attr = int(file_mode, 8) << 16
                        zip_file.writestr(info, git(repo, "cat-file", "blob", oid), ZIP_DEFLATED)
                        continue
                    source = repo / relative
                    check_ancestors(repo, Path(relative))
                    if source.is_symlink():
                        info = ZipInfo(name)
                        info.create_system = 3
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                        zip_file.writestr(info, os.fsencode(os.readlink(source)))
                    elif source.is_file():
                        zip_file.write(source, name)
                    elif source.is_dir():
                        raise ValueError(f"Unsupported nested checkout or directory: {name}")
                    elif mode == "uncommitted" and relative in committed:
                        manifest["deleted"].append(name)
                if mode == "commit" and not any(n.startswith(project + "/") for n in zip_file.namelist()):
                    raise ValueError(f"No files for {project} at {revision}")
            zip_file.writestr(MANIFEST, json.dumps(manifest, indent=2) + "\n")
        inspect_archive(archive)
        os.link(archive, destination)
    print(destination)


def check_ancestors(root, path):
    for parent in path.parents:
        current = root / parent
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ValueError(f"Path has a non-directory or symlink parent: {current}")


def inspect_archive(archive, stage=None):
    with ZipFile(archive) as zip_file:
        infos = zip_file.infolist()
        if len({info.filename for info in infos}) != len(infos):
            raise ValueError(f"Duplicate archive entries: {archive}")
        if zip_file.testzip() is not None:
            raise ValueError(f"Corrupt archive: {archive}")
        manifest = json.loads(zip_file.read(MANIFEST)) if MANIFEST in zip_file.namelist() else None
        entries = {}
        directories = set()
        for info in infos:
            name = info.filename
            if name == MANIFEST:
                continue
            if info.is_dir():
                directory = name.removesuffix("/")
                if directory not in PROJECTS:
                    project_path(directory)
                directories.add(directory)
                continue
            path = project_path(name)
            mode = info.external_attr >> 16 if info.create_system == 3 else 0
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFLNK):
                raise ValueError(f"Unsupported archive entry: {name}")
            entries[name] = (path, mode)
        spellings = {}
        for name in set(entries) | directories:
            if (name in entries and name in directories) or any(str(parent) in entries for parent in PurePosixPath(name).parents):
                raise ValueError(f"Conflicting archive entries: {name}")
            for path in (PurePosixPath(name), *PurePosixPath(name).parents):
                spelling = str(path)
                if spellings.setdefault(spelling.casefold(), spelling) != spelling:
                    raise ValueError(f"Case-colliding archive entries: {name}")
        projects = {path.parts[0] for path, _ in entries.values()}
        deleted = set()
        mode = "legacy"
        if manifest is not None:
            mode = manifest["mode"]
            listed = set(manifest["projects"])
            if manifest["version"] != 1 or mode not in {"commit", "tracked", "visible", "uncommitted"} or not listed <= set(PROJECTS) or not projects <= listed:
                raise ValueError(f"Invalid transfer manifest: {archive}")
            deleted = set(manifest["deleted"])
            for name in deleted:
                if project_path(name).parts[0] not in listed or name in entries or mode != "uncommitted":
                    raise ValueError(f"Invalid deletion: {name}")
            projects = listed
        for name, (path, file_mode) in entries.items():
            if stat.S_ISLNK(file_mode):
                target = safe_link(name, zip_file.read(name))
            if stage is not None:
                output = stage / path
                check_ancestors(stage, Path(path))
                output.parent.mkdir(parents=True, exist_ok=True)
                if output.exists() or output.is_symlink():
                    raise ValueError(f"Overlapping archive files: {name}")
                if stat.S_ISLNK(file_mode):
                    output.symlink_to(target)
                else:
                    with zip_file.open(name) as source, output.open("xb") as file:
                        shutil.copyfileobj(source, file)
                    output.chmod(0o755 if file_mode & 0o111 else 0o644)
        return mode, projects, set(entries), deleted, manifest


def commit_scope(repo, paths, message, *, imported=()):
    if imported:
        pathspec = b"".join(os.fsencode(path) + b"\0" for path in sorted(imported))
        git(repo, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", input_data=pathspec)
    if not git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths):
        return False
    git(repo, "add", "-A", "--", *paths)
    if not git(repo, "diff", "--cached", "--name-only", "-z", "--", *paths):
        return False
    git(repo, "commit", "--only", "-m", message, "--", *paths)
    return True


def refresh(root, stage, projects):
    backup = Path(tempfile.mkdtemp(prefix=f".{root.name}-zip-transfer-backup-", dir=root.parent))
    moved = []
    installed = []
    try:
        for project in sorted(projects):
            if (root / project).exists():
                (root / project).rename(backup / project)
                moved.append(project)
            (stage / project).rename(root / project)
            installed.append(project)
    except OSError:
        for project in reversed(installed):
            (root / project).rename(stage / project)
        for project in reversed(moved):
            (backup / project).rename(root / project)
        raise
    print(f"Previous project folders: {backup}", flush=True)


def restore(root, args):
    projects, files, deleted = set(), set(), set()
    with tempfile.TemporaryDirectory(prefix=".zip-transfer-stage-", dir=root) as tmp:
        stage = Path(tmp)
        for archive in args.archives:
            mode, covered, entries, removed, _ = inspect_archive(archive, stage)
            if (files | deleted) & (entries | removed):
                raise ValueError(f"Overlapping archive operations: {archive}")
            if args.full_refresh and (mode not in {"commit", "tracked", "visible"} or covered & projects):
                raise ValueError(f"Full refresh requires one complete snapshot per project: {archive}")
            projects |= covered
            files |= entries
            deleted |= removed
            if args.full_refresh and any(not (stage / project).is_dir() for project in covered):
                raise ValueError(f"Empty project snapshot: {archive}")

        if not projects or not (files or deleted):
            raise ValueError("No project files or deletions to restore.")
        scopes = {}
        for project in sorted(projects):
            repo, prefix = layout(root, project)
            if args.full_refresh:
                if repo != root or any(".git" in dirs or ".git" in files for _, dirs, files in os.walk(root / project)):
                    raise ValueError(f"Full refresh needs parent-level Git and no nested .git: {project}")
            scopes.setdefault(repo, []).append(prefix or ".")
        for repo in scopes:
            check_git_state(repo)
        if not args.full_refresh:
            for name in sorted(files | deleted):
                target = root / name
                check_ancestors(root, Path(name))
                if target.is_dir() and not target.is_symlink():
                    raise ValueError(f"Delta cannot replace a directory: {name}")
                if target.exists() or target.is_symlink():
                    project = project_path(name).parts[0]
                    repo, prefix = layout(root, project)
                    relative = name if prefix else name.split("/", 1)[1]
                    ignored = subprocess.run(
                        ["git", "-C", str(repo), "check-ignore", "-q", "--", f"./{relative}"],
                        check=False,
                    ).returncode
                    if ignored == 0:
                        raise ValueError(f"Delta would overwrite or delete an ignored local path: {name}")
                    if ignored != 1:
                        raise ValueError(f"Could not check ignore rules for {name}")
        for repo, paths in scopes.items():
            if commit_scope(repo, paths, "Checkpoint local work before zip transfer"):
                print(f"Checkpoint {repo}: {git(repo, 'rev-parse', '--short', 'HEAD').decode().strip()}", flush=True)
        if args.full_refresh:
            refresh(root, stage, projects)
            if commit_scope(root, sorted(projects), "Refresh projects from zip transfer", imported=files):
                print(f"Refresh commit: {git(root, 'rev-parse', '--short', 'HEAD').decode().strip()}")
        else:
            for name in sorted(deleted):
                (root / name).unlink(missing_ok=True)
            for name in sorted(files):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                (stage / name).replace(target)
            print(f"Applied {len(files)} files and {len(deleted)} deletions to the working tree.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Bloop folder (default: current directory)")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("zip", help="Create a Git-selected ZIP")
    options = make.add_mutually_exclusive_group()
    options.add_argument("--mode", choices=["tracked", "visible", "uncommitted"], default="tracked")
    options.add_argument("--commit", help="Export a complete snapshot from this Git commit")
    make.add_argument("--projects", nargs="+", choices=PROJECTS)
    make.add_argument("--output", type=Path)
    browse = commands.add_parser("inspect", help="Validate and list a ZIP without applying it")
    browse.add_argument("archives", type=Path, nargs="+")
    apply = commands.add_parser("unzip", help="Checkpoint projects and apply ZIPs")
    apply.add_argument("archives", type=Path, nargs="+")
    apply.add_argument("--full-refresh", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if args.command == "zip":
        if args.projects and len(set(args.projects)) != len(args.projects):
            parser.error("Select each project only once.")
        export(root, args)
    elif args.command == "unzip":
        restore(root, args)
    else:
        for archive in args.archives:
            mode, projects, files, deleted, manifest = inspect_archive(archive)
            print(f"{archive}: {mode}, {len(files)} files, {len(deleted)} deletions")
            for project in sorted(projects):
                revision = manifest["revisions"].get(project) if manifest else None
                print(f"  {project}" + (f" ({revision})" if revision else ""))
            for name in sorted(files):
                print(f"  + {name}")
            for name in sorted(deleted):
                print(f"  - {name}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"zip-transfer: {exc}")
