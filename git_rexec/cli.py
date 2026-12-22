#!/usr/bin/env python3
#
# Author: James Cherti
# URL: https://github.com/jamescherti/git-rexec
# Version: 1.1.4
#
# Copyright (C) 2019-2026 James Cherti
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program. If not, see <https://www.gnu.org/licenses/>.
#
"""Find Git repositories and execute commands against them in parallel.

This script allows for finding Git repositories within a directory structure and
executing commands against them. It supports conditional filtering, background
execution, and sequential foreground execution.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from multiprocessing import cpu_count
from pathlib import Path

from .colors import HAS_COLORAMA, Fore, colorama_init
from .command_execution import (
    EXIT_CANNOT_EXECUTE,
    EXIT_COMMAND_NOT_FOUND,
    CommandResult,
    RepoContext,
    command_exists,
    execute_parallel_tasks,
)
from .git_backend import GitBackend
from .git_discovery import discover_repos, format_parallel_output

try:
    from setproctitle import setproctitle

    HAS_SETPROCTITLE: bool = True
except ImportError:
    HAS_SETPROCTITLE = False


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments.

    :return: Parsed arguments.
    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=(
            "Find Git repositories and execute commands against them in parallel."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-C",
        "--directory",
        type=Path,
        action="append",
        dest="directories",
        metavar="DIRECTORY",
        help="Root directory to search (repeatable, defaults to the current directory)",
    )
    parser.add_argument(
        "-e",
        "--exclude-dir",
        action="append",
        default=[],
        help="Exclude a specific directory and all of its subdirectories",
    )

    parser.add_argument(
        "-u",
        "--unrestricted",
        action="store_true",
        help=(
            "Ignore all restrictions: do not honor --exclude-dir entries or "
            ".git-rexec-ignore marker files"
        ),
        default=False,
    )

    parser.add_argument(
        "-E",
        "--exclude",
        action="append",
        default=[],
        help=(
            "Exclude repositories whose directory name matches the glob "
            "pattern (repeatable). With --full-path, match the full path "
            "instead."
        ),
    )
    parser.add_argument(
        "-f",
        "--full-path",
        action="store_true",
        help=(
            "Match --exclude glob patterns against the full repository path "
            "instead of the directory name"
        ),
        default=False,
    )
    parser.add_argument(
        "-p",
        "--parallel",
        action="store_true",
        help="Execute the command in parallel using threads",
        default=False,
    )
    parser.add_argument(
        "-x",
        "--exit-on-error",
        action="store_true",
        help="Stop on the first command failure",
    )
    parser.add_argument(
        "-i",
        "--if-exec",
        type=str,
        help="Execute commands only if this check returns exit code 0.",
        default=None,
    )
    parser.add_argument(
        "-j",
        "--jobs",
        # If someone passes -j <= 0, max_workers will be set to 1
        type=lambda x: max(1, int(x)),
        dest="max_workers",
        help="Maximum number of processors/workers to use",
        default=max(1, cpu_count() or 1),
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help=(
            "Quiet mode. Suppresses the informational log prefixes "
            "([EXEC] and [EXEC-P]) that precede execution output."
        ),
        default=False,
    )
    parser.add_argument(
        "-s",
        "--include-sub-repos",
        action="store_true",
        help="Include sub-repositories (e.g., Git worktrees and submodules)",
        default=False,
    )
    parser.add_argument(
        "--print",
        action="store_true",
        help="Print the paths (only when no command is provided)",
        default=False,
    )
    parser.add_argument(
        "--print0",
        action="store_true",
        help=(
            "Separate the paths with a null character (only when no "
            "command is provided)"
        ),
        default=False,
    )
    parser.add_argument(
        "exec_cmd",
        type=str,
        nargs="*",
        help="The command to execute. You can use -- to pass options.",
    )

    args: argparse.Namespace = parser.parse_args()

    if args.max_workers < 1:
        parser.error("--jobs must be at least 1")

    return args


def _matches_exclude_glob(
    path: Path, patterns: list[str], *, full_path: bool = False
) -> bool:
    """Return whether a repository path matches any exclude glob pattern.

    By default the pattern is matched against the repository directory's
    basename, mirroring fd's default behavior. When full_path is True, the
    pattern is matched against the full path and every ancestor directory,
    mirroring fd's --full-path behavior, so a prefix pattern also excludes
    repositories nested below a matching directory.

    Matching uses 'pathlib.Path.match', so patterns may be absolute
    (e.g. '/home/git-repo*') or relative (e.g. 'git-repo*'), where
    '*' matches within a single path segment.

    :param path: Repository path to test.
    :param patterns: Glob patterns from the '-E'/'--exclude' option.
    :param full_path: When True, match the full path and ancestors;
        otherwise match the directory name only.
    :return: True when any pattern matches the relevant part of the path.
    """
    candidates: tuple[Path, ...] = (
        (path, *path.parents) if full_path else (Path(path.name),)
    )
    return any(
        candidate.match(pattern) for pattern in patterns for candidate in candidates
    )


def print_error_summary(errors: list[tuple[Path, CommandResult]]) -> int:
    """Print a summary of execution errors.

    :param errors: list of tuples containing path and result.
    :return: The final exit code (1 if errors exist, else 0).
    """
    if not errors:
        return 0

    print()
    print(f"{Fore.RED}Errors:{Fore.RESET}")

    final_errno: int = 0
    for repo_path, result in errors:
        cmd_display: str = " ".join(result.command)
        if result.returncode != 0:
            final_errno = 1
            if result.returncode == EXIT_COMMAND_NOT_FOUND:
                msg: str = "Command not found"
            else:
                msg = f"errno {result.returncode}"

            print(f"{Fore.RED}  - {repo_path}: {msg}: {cmd_display}{Fore.RESET}")

    return final_errno


def _validate_directories(directories: list[Path]) -> None:
    """Exit with an error when a supplied directory does not exist.

    :param directories: Directory paths to validate.
    """
    for directory in directories:
        if not directory.is_dir():
            print(f"Error: Directory not found: '{directory}'", file=sys.stderr)
            sys.exit(1)


def _parse_if_exec(if_exec: str | None) -> list[str] | None:
    """Split the raw --if-exec value into a command list.

    Exits with an error on invalid quoting or an empty command.

    :param if_exec: Raw --if-exec string, or None when not supplied.
    :return: The command list, or None when --if-exec was not supplied.
    """
    if not if_exec:
        return None

    try:
        if_exec_cmd = shlex.split(if_exec)
    except ValueError as err:
        print(f"Error parsing --if-exec: {err}", file=sys.stderr)
        sys.exit(2)

    if not if_exec_cmd:
        print("Error: --if-exec command cannot be empty", file=sys.stderr)
        sys.exit(2)

    return if_exec_cmd


def _collect_repos(
    args: argparse.Namespace,
    directories: list[Path],
    git_backend: GitBackend,
) -> set[Path]:
    """Discover repositories and apply '--exclude' glob filtering.

    Exits with an error when discovery fails or a repository cannot be
    scanned.

    :param args: Parsed command-line arguments.
    :param directories: Directories to scan.
    :param git_backend: GitBackend instance for plumbing operations.
    :return: The set of discovered repository paths.
    """
    try:
        repos: set[Path] = discover_repos(
            git_backend,
            directories,
            args.max_workers,
            args.exclude_dir,
            include_sub_repos=args.include_sub_repos,
            unrestricted=args.unrestricted,
        )
    except (OSError, subprocess.CalledProcessError) as err:
        print(f"Error discovering repositories: {err}", file=sys.stderr)
        sys.exit(1)

    # Exclude repositories matching glob patterns (e.g. git-repo*)
    if args.exclude:
        repos = {
            repo
            for repo in repos
            if not _matches_exclude_glob(repo, args.exclude, full_path=args.full_path)
        }

    return repos


def _run_parallel_stage(
    args: argparse.Namespace,
    repos: set[Path],
    if_exec_cmd: list[str] | None,
) -> list[RepoContext]:
    """Run the parallel filter/execution stage over discovered repos.

    Exits with an error when a worker reports a processing failure.

    :param args: Parsed command-line arguments.
    :param repos: Set of discovered repository paths.
    :param if_exec_cmd: Command list for the conditional filter.
    :return: The list of processed repository contexts.
    """
    # setup background command list if needed
    exec_parallel_cmd: list[str] | None = (
        args.exec_cmd if (args.parallel and args.exec_cmd) else None
    )

    # Parallel Processing (Filter + Background Exec)
    if not exec_parallel_cmd and not if_exec_cmd:
        return [RepoContext(path=repo) for repo in sorted(repos)]

    try:
        return execute_parallel_tasks(
            repos,
            exec_parallel_cmd,
            if_exec_cmd,
            args.max_workers,
            exit_on_error=args.exit_on_error,
        )
    except RuntimeError as err:
        print(err, file=sys.stderr)
        sys.exit(1)


def _foreground_command(args: argparse.Namespace) -> str:
    """Build the display string for the sequential foreground command.

    :param args: Parsed command-line arguments.
    :return: The joined command string, or an empty string when there is no
        foreground command or quiet mode is active.
    """
    if not args.exec_cmd or args.parallel or args.quiet:
        return ""

    return (
        subprocess.list2cmdline(args.exec_cmd)
        if os.name == "nt"
        else shlex.join(args.exec_cmd)
    )


def _handle_parallel_result(
    context: RepoContext,
    *,
    quiet: bool,
    execution_errors: list[tuple[Path, CommandResult]],
) -> None:
    """Print a background execution result and record its failure.

    :param context: Repository context that may carry a parallel result.
    :param quiet: Suppress informational headers.
    :param execution_errors: List collecting failed (path, result) pairs.
    """
    if not context.parallel_result:
        return

    output_display: str = format_parallel_output(
        context.path, context.parallel_result, quiet=quiet
    )
    if output_display:
        print(output_display, end="")

    if context.parallel_result.returncode != 0:
        execution_errors.append((context.path, context.parallel_result))


def _execute_foreground(
    args: argparse.Namespace,
    repo_path: Path,
    fg_cmd_str: str,
    execution_errors: list[tuple[Path, CommandResult]],
) -> None:
    """Run the command sequentially for one repository, recording failures.

    :param args: Parsed command-line arguments.
    :param repo_path: Repository path to execute the command in.
    :param fg_cmd_str: Command string for the informational header.
    :param execution_errors: List collecting failed (path, result) pairs.
    """
    if not args.quiet:
        print(
            f"{Fore.YELLOW}[EXEC] {repo_path}: {fg_cmd_str}{Fore.RESET}",
            flush=True,
        )

    try:
        # Run interactively/sequentially (capture=False allows interaction)
        # However, for consistency with error tracking, we might want to
        # capture. Usually --exec implies seeing output immediately.
        # subprocess.check_call lets stdout/stderr flow directly to the
        # terminal, matching the previous logic.
        if not command_exists(args.exec_cmd[0], cwd=repo_path):
            execution_errors.append(
                (
                    repo_path,
                    CommandResult(
                        command=args.exec_cmd, returncode=EXIT_COMMAND_NOT_FOUND
                    ),
                )
            )
            return

        subprocess.check_call(args.exec_cmd, cwd=repo_path)
    except subprocess.CalledProcessError as err:
        # Construct a dummy result for the error summary
        execution_errors.append(
            (
                repo_path,
                CommandResult(command=args.exec_cmd, returncode=err.returncode),
            )
        )
    except FileNotFoundError:
        execution_errors.append(
            (
                repo_path,
                CommandResult(command=args.exec_cmd, returncode=EXIT_COMMAND_NOT_FOUND),
            )
        )
    except OSError:
        execution_errors.append(
            (
                repo_path,
                CommandResult(command=args.exec_cmd, returncode=EXIT_CANNOT_EXECUTE),
            )
        )


def _run() -> None:
    """Execute the main command-line interface."""
    if HAS_SETPROCTITLE:
        setproctitle(Path(sys.argv[0]).name)

    if HAS_COLORAMA:
        colorama_init()

    # Disable git prompting
    os.environ["GIT_TERMINAL_PROMPT"] = "0"

    args: argparse.Namespace = parse_args()

    # Check for empty action
    if not args.exec_cmd and not args.print and not args.print0:
        print("Nothing to do.", file=sys.stderr)
        sys.exit(2)

    directories: list[Path] = args.directories or [Path.cwd()]
    _validate_directories(directories)

    if_exec_cmd: list[str] | None = _parse_if_exec(args.if_exec)

    git_backend = GitBackend(backend="git")

    # Discover Repositories
    repos: set[Path] = _collect_repos(args, directories, git_backend)

    # Parallel Processing (Filter + Background Exec)
    processed_repos: list[RepoContext] = _run_parallel_stage(args, repos, if_exec_cmd)

    execution_errors: list[tuple[Path, CommandResult]] = []
    fg_cmd_str: str = _foreground_command(args)

    # Main Loop: Display results and run sequential commands
    for context in processed_repos:
        repo_path: Path = context.path

        # Handle Background Execution Results
        _handle_parallel_result(
            context, quiet=args.quiet, execution_errors=execution_errors
        )

        # Handle Foreground Execution
        if args.exec_cmd and not args.parallel:
            _execute_foreground(args, repo_path, fg_cmd_str, execution_errors)

            if args.exit_on_error and execution_errors:
                break

        # If no commands were run, just list the repo
        if not args.exec_cmd:
            if args.print0:
                print(repo_path, end="\0")
            elif args.print:
                print(repo_path)

    # Final Error Summary
    sys.exit(print_error_summary(execution_errors))


def command_line_interface() -> None:
    """Entry point with signal and pipe exception handling."""
    try:
        _run()
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        sys.exit(141)
