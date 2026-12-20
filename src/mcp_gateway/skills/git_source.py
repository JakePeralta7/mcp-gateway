"""HTTPS-only git fetch and bounded ``SKILL.md`` discovery for skill sources.

This module reads git objects only: no working tree is ever checked out, so
repository hooks, smudge/clean filters and submodule checkouts can never
execute. It rejects symlinks, gitlinks (submodules) and Git LFS pointer blobs,
enforces byte/file/depth/skill budgets while walking, and reuses
:func:`mcp_gateway.skills.catalog.validate_and_build` so synced bundles obey the
same contract as hand-authored catalog entries.

Credentials are passed to dulwich as arguments, never embedded in the URL, and
never appear in raised error messages.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urljoin, urlsplit, urlunsplit

from dulwich.client import get_transport_and_path
from dulwich.config import ConfigDict
from dulwich.objects import Blob, Commit, Tag, Tree
from dulwich.repo import ObjectID, Ref, Repo

from mcp_gateway.skills.catalog import (
    SKILL_FILE,
    ValidatedSkill,
    frontmatter,
    validate_and_build,
)

logger = logging.getLogger(__name__)

HEX_SHA = re.compile(r"^[0-9a-f]{40}$")
_REF_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//")
_LFS_PREFIX = b"version https://git-lfs"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5
_MODE_TYPE = 0o170000
_MODE_TREE = 0o040000
_MODE_SYMLINK = 0o120000
_MODE_GITLINK = 0o160000

# Categories surfaced to the API/UI. Free-form git/dulwich text is never
# returned: callers see one of these plus a short sanitized message.
ERROR_CATEGORIES = frozenset(
    {
        "invalid_url",
        "host_not_allowed",
        "invalid_ref",
        "auth_failed",
        "not_found",
        "timeout",
        "tls",
        "too_large",
        "invalid_skill",
        "conflict",
        "unsupported",
        "fetch_failed",
    }
)


class SkillSourceError(ValueError):
    """A sanitized, categorized source failure."""

    def __init__(self, category: str, message: str) -> None:
        if category not in ERROR_CATEGORIES:
            category = "fetch_failed"
        super().__init__(message)
        self.category = category
        self.message = message


@dataclass(frozen=True)
class SourceLimits:
    """Hard budgets applied while walking a fetched tree."""

    max_repo_bytes: int = 32 * 1024 * 1024
    max_skills: int = 256
    max_depth: int = 6
    max_files: int = 4096


@dataclass(frozen=True)
class DiscoveredSkill:
    """One validated skill bundle and its repository-relative directory."""

    path: str
    validated: ValidatedSkill


@dataclass(frozen=True)
class FetchedSnapshot:
    """A resolved commit and every validated skill found beneath the subdir."""

    commit: str
    skills: tuple[DiscoveredSkill, ...]


def sanitize_repo_url(url: str) -> str:
    """Return a display-safe URL: no userinfo, query or fragment."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    if not parts.scheme or not parts.hostname:
        return ""
    netloc = parts.hostname
    if parts.port is not None:
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, "", ""))


def _blocked_host(host: str) -> bool:
    """Loopback/private/link-local/metadata literals are never fetchable."""
    lowered = host.strip().lower()
    if lowered in {"localhost", "localhost.localdomain"}:
        return True
    try:
        address = ipaddress.ip_address(lowered.strip("[]"))
    except ValueError:
        return False
    return bool(
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _host_allowed(host: str, allowed_hosts: tuple[str, ...] | list[str]) -> bool:
    lowered = host.strip().lower()
    for entry in allowed_hosts:
        candidate = entry.strip().lower()
        if not candidate:
            continue
        if candidate.startswith("*."):
            suffix = candidate[1:]
            if lowered.endswith(suffix) and lowered != suffix[1:]:
                return True
        elif lowered == candidate:
            return True
    return False


def validate_repo_url(url: str, allowed_hosts: tuple[str, ...] | list[str]) -> str:
    """Enforce HTTPS-only, credential-free, allowlisted repository URLs.

    Returns the normalized URL. Rejecting userinfo here is what keeps tokens
    out of stored URLs, logs and API responses.
    """
    raw = url.strip()
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise SkillSourceError("invalid_url", "repository URL is not valid") from exc
    if parts.scheme.lower() != "https":
        raise SkillSourceError("invalid_url", "repository URL must use https")
    if parts.username is not None or parts.password is not None:
        raise SkillSourceError(
            "invalid_url", "repository URL must not embed credentials; use the token field"
        )
    if parts.query or parts.fragment:
        raise SkillSourceError("invalid_url", "repository URL must not carry a query or fragment")
    host = parts.hostname
    if not host:
        raise SkillSourceError("invalid_url", "repository URL must name a host")
    if _blocked_host(host):
        raise SkillSourceError("host_not_allowed", "repository host is not allowed")
    if not _host_allowed(host, allowed_hosts):
        raise SkillSourceError("host_not_allowed", "repository host is not in the allowlist")
    if not parts.path or parts.path == "/":
        raise SkillSourceError("invalid_url", "repository URL must include a path")
    return sanitize_repo_url(raw)


def validate_ref(ref: str) -> str:
    """Validate a branch/tag/SHA ref before handing it to git."""
    value = ref.strip()
    if not value or len(value) > 200:
        raise SkillSourceError("invalid_ref", "ref must be 1-200 characters")
    if HEX_SHA.fullmatch(value):
        return value
    if value.startswith("-") or value.startswith("/") or value.endswith("/"):
        raise SkillSourceError("invalid_ref", "ref is not a valid git ref")
    if _REF_FORBIDDEN.search(value) or value.endswith("."):
        raise SkillSourceError("invalid_ref", "ref is not a valid git ref")
    if any(part.endswith(".lock") for part in value.split("/")):
        raise SkillSourceError("invalid_ref", "ref is not a valid git ref")
    return value


def validate_subdir(subdir: str) -> str:
    """Normalize a repository subdirectory, rejecting traversal."""
    value = subdir.strip().strip("/")
    if not value:
        return ""
    if len(value) > 500:
        raise SkillSourceError("invalid_url", "subdirectory is too long")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise SkillSourceError("invalid_url", "subdirectory must be a relative path")
    return "/".join(parts)


def _redact(text: str, token: str | None) -> str:
    if token:
        text = text.replace(token, "***")
    text = re.sub(r"https?://\S+", "<url>", text)
    text = " ".join(text.split())
    return text[:200]


def _classify(exc: BaseException, token: str | None) -> SkillSourceError:
    message = _redact(str(exc), token).lower()
    if "401" in message or "403" in message or "auth" in message or "credential" in message:
        return SkillSourceError("auth_failed", "repository authentication failed")
    if "404" in message or "not found" in message or "not a git" in message:
        return SkillSourceError("not_found", "repository or ref was not found")
    if "timed out" in message or "timeout" in message:
        return SkillSourceError("timeout", "repository fetch timed out")
    if "ssl" in message or "tls" in message or "certificate" in message:
        return SkillSourceError("tls", "repository TLS verification failed")
    return SkillSourceError("fetch_failed", "repository fetch failed")


def _resolve_remote_ref(refs: Mapping[Any, Any], ref: str) -> bytes:
    candidates = (
        [ref]
        if ref.startswith("refs/")
        else [
            ref,
            f"refs/heads/{ref}",
            # Prefer the peeled commit for annotated tags so a shallow fetch
            # does not stop at the tag object.
            f"refs/tags/{ref}^{{}}",
            f"refs/tags/{ref}",
            f"refs/remotes/origin/{ref}",
        ]
    )
    for candidate in candidates:
        sha = refs.get(candidate.encode("utf-8"))
        if sha is not None:
            return bytes(sha)
    if HEX_SHA.fullmatch(ref):
        return ref.encode("ascii")
    raise SkillSourceError("not_found", "ref was not found in the repository")


def _peel_to_commit(repo: Repo, sha: bytes) -> Commit:
    current: bytes = sha
    for _ in range(4):
        obj = repo[current]
        if isinstance(obj, Commit):
            return obj
        if isinstance(obj, Tag):
            # Tag.object is (object class, sha); peel to the sha.
            current = obj.object[1]
            continue
        break
    raise SkillSourceError("not_found", "ref does not point at a commit")


def _tree_entry(repo: Repo, tree: Tree, name: bytes):
    for entry in tree.iteritems():
        if entry.path == name:
            return entry
    return None


def _resolve_subdir_tree(repo: Repo, root_tree: Tree, subdir: str) -> tuple[Tree, str]:
    tree = root_tree
    for part in [segment for segment in subdir.split("/") if segment]:
        entry = _tree_entry(repo, tree, part.encode("utf-8"))
        if entry is None or entry.mode & _MODE_TYPE != _MODE_TREE:
            raise SkillSourceError("not_found", "subdirectory was not found in the repository")
        child = repo[entry.sha]
        if not isinstance(child, Tree):
            raise SkillSourceError("not_found", "subdirectory was not found in the repository")
        tree = child
    return tree, subdir


@dataclass
class _WalkedFile:
    path: str
    content: bytes


def _walk_tree(
    repo: Repo,
    tree: Tree,
    *,
    prefix: str,
    depth: int,
    limits: SourceLimits,
    budget: list[int],
    files: list[_WalkedFile],
) -> None:
    if depth > limits.max_depth:
        raise SkillSourceError("too_large", "repository tree exceeds the maximum depth")
    for entry in sorted(tree.iteritems(), key=lambda item: item.path):
        try:
            name = entry.path.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SkillSourceError("unsupported", "repository contains a non-UTF-8 path") from exc
        if name.startswith("."):
            continue
        path = f"{prefix}/{name}" if prefix else name
        kind = entry.mode & _MODE_TYPE
        if kind == _MODE_TREE:
            child = repo[entry.sha]
            if not isinstance(child, Tree):
                raise SkillSourceError("unsupported", "repository tree entry is not a tree")
            _walk_tree(
                repo,
                child,
                prefix=path,
                depth=depth + 1,
                limits=limits,
                budget=budget,
                files=files,
            )
            continue
        if kind == _MODE_SYMLINK:
            raise SkillSourceError("unsupported", "repository contains a symlink")
        if kind == _MODE_GITLINK:
            raise SkillSourceError("unsupported", "repository contains a submodule")
        blob = repo[entry.sha]
        if not isinstance(blob, Blob):
            raise SkillSourceError("unsupported", "repository tree entry is not a blob")
        content = bytes(blob.data)
        if content.startswith(_LFS_PREFIX):
            raise SkillSourceError("unsupported", "repository contains a Git LFS pointer")
        budget[0] += len(content)
        if budget[0] > limits.max_repo_bytes:
            raise SkillSourceError("too_large", "repository exceeds the maximum size")
        if len(files) >= limits.max_files:
            raise SkillSourceError("too_large", "repository exceeds the maximum file count")
        files.append(_WalkedFile(path=path, content=content))


def _decode_text(path: str, content: bytes) -> str:
    if b"\x00" in content:
        raise SkillSourceError("invalid_skill", f"skill file {path!r} is binary")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillSourceError("invalid_skill", f"skill file {path!r} is not UTF-8 text") from exc


def _skill_roots(files: list[_WalkedFile]) -> dict[str, list[_WalkedFile]]:
    """Group files under the deepest directory that contains a SKILL.md."""
    roots = sorted(
        {
            file.path.rsplit("/", 1)[0] if "/" in file.path else ""
            for file in files
            if file.path.rsplit("/", 1)[-1] == SKILL_FILE
        },
        key=lambda value: (value.count("/") if value else -1, value),
        reverse=True,
    )
    grouped: dict[str, list[_WalkedFile]] = {root: [] for root in roots}
    for file in files:
        for root in roots:
            if root == "" or file.path == root or file.path.startswith(root + "/"):
                grouped[root].append(file)
                break
    return grouped


def discover_skills(
    repo: Repo,
    commit: Commit,
    *,
    subdir: str = "",
    workspace_id: int,
    is_global: bool,
    limits: SourceLimits | None = None,
) -> tuple[DiscoveredSkill, ...]:
    """Walk a fetched tree and validate every skill bundle it contains."""
    limits = limits or SourceLimits()
    root_tree = repo[commit.tree]
    if not isinstance(root_tree, Tree):
        raise SkillSourceError("unsupported", "commit root is not a tree")
    tree, prefix = _resolve_subdir_tree(repo, root_tree, subdir)
    files: list[_WalkedFile] = []
    _walk_tree(
        repo,
        tree,
        prefix=prefix,
        depth=0,
        limits=limits,
        budget=[0],
        files=files,
    )
    grouped = _skill_roots(files)
    if len(grouped) > limits.max_skills:
        raise SkillSourceError("too_large", "repository contains too many skills")
    discovered: list[DiscoveredSkill] = []
    seen_names: set[str] = set()
    for root, bundle_files in grouped.items():
        manifest = next(file for file in bundle_files if file.path.rsplit("/", 1)[-1] == SKILL_FILE)
        manifest_text = _decode_text(manifest.path, manifest.content)
        try:
            meta = frontmatter(manifest_text)
        except Exception as exc:  # noqa: BLE001 - normalized to a catalog error below
            raise SkillSourceError("invalid_skill", "SKILL.md frontmatter is invalid") from exc
        name = meta.get("name")
        description = meta.get("description")
        if not isinstance(name, str) or not isinstance(description, str):
            raise SkillSourceError("invalid_skill", "SKILL.md requires string name and description")
        if name in seen_names:
            raise SkillSourceError("invalid_skill", f"duplicate skill name {name!r}")
        seen_names.add(name)
        payload_files = []
        for file in bundle_files:
            relative = file.path[len(root) + 1 :] if root else file.path
            if relative == SKILL_FILE:
                continue
            payload_files.append(
                {"path": relative, "content": _decode_text(file.path, file.content)}
            )
        try:
            validated = validate_and_build(
                {
                    "workspace_id": workspace_id,
                    "is_global": is_global,
                    "name": name,
                    "description": description,
                    "manifest": manifest_text,
                    "files": payload_files,
                    "enabled": True,
                }
            )
        except Exception as exc:  # noqa: BLE001 - SkillCatalogError and friends
            raise SkillSourceError(
                "invalid_skill", f"skill {name!r} failed catalog validation"
            ) from exc
        discovered.append(DiscoveredSkill(path=root, validated=validated))
    return tuple(sorted(discovered, key=lambda item: item.validated.name))


@dataclass
class FetchGuard:
    """Wall-clock, byte and host policy for one outbound fetch.

    The HTTP layer checks this guard before every request and after every
    response chunk, so a hung/redirecting/oversized server aborts inside the
    worker thread instead of holding the source advisory lock forever.
    """

    max_bytes: int
    timeout_seconds: int
    allowed_hosts: tuple[str, ...] | None = None
    started: float = field(default_factory=time.monotonic)
    consumed: int = 0

    def check_deadline(self) -> None:
        if time.monotonic() - self.started > self.timeout_seconds:
            raise SkillSourceError("timeout", "repository fetch timed out")

    def check_url(self, url: str) -> None:
        self.check_deadline()
        if self.allowed_hosts is None:
            return
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise SkillSourceError("invalid_url", "redirect target is not a valid URL") from exc
        host = parts.hostname
        if (
            parts.scheme.lower() != "https"
            or not host
            or _blocked_host(host)
            or not _host_allowed(host, self.allowed_hosts)
        ):
            raise SkillSourceError("host_not_allowed", "redirect target is not allowed")

    def consume(self, size: int) -> None:
        self.check_deadline()
        self.consumed += size
        if self.consumed > self.max_bytes:
            raise SkillSourceError("too_large", "repository download exceeds the maximum size")


class _BoundedResponse:
    """urllib3 response proxy that enforces a FetchGuard on every read."""

    def __init__(self, response: Any, guard: FetchGuard) -> None:
        object.__setattr__(self, "_response", response)
        object.__setattr__(self, "_guard", guard)

    def read(self, amt: int | None = None) -> bytes:
        data = self._response.read(amt)
        self._guard.consume(len(data))
        return data

    def __getattr__(self, name: str) -> Any:
        return getattr(self._response, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._response, name, value)


class _GuardedPoolManager:
    """urllib3 pool-manager proxy: host policy on every hop + byte cap.

    Automatic redirects are disabled; this proxy follows redirects itself so
    each hop is validated against HTTPS and the host allowlist before any
    request is made (urllib3 would otherwise follow a redirect internally
    before dulwich ever sees the final URL). Authentication is only ever sent
    to an allowlisted host because a cross-host hop is rejected first.
    """

    def __init__(self, manager: Any, guard: FetchGuard) -> None:
        self._manager = manager
        self._guard = guard

    def __getattr__(self, name: str) -> Any:
        # Delegate everything dulwich touches on the pool manager (headers,
        # connection_pool_kw, proxy config, ...). Internal names never
        # delegate so copy/pickle probes cannot recurse through _manager.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_manager"), name)

    def request(self, method: str, url: str, **kwargs: Any) -> _BoundedResponse:
        kwargs["redirect"] = False
        current = url
        for _hop in range(_MAX_REDIRECTS + 1):
            self._guard.check_url(current)
            response = self._manager.request(method, current, **kwargs)
            status = int(getattr(response, "status", 200))
            location = (
                response.headers.get("Location")
                if status in _REDIRECT_STATUSES and hasattr(response, "headers")
                else None
            )
            if not location:
                return _BoundedResponse(response, self._guard)
            target = urljoin(current, location)
            try:
                self._guard.check_url(target)
            except SkillSourceError:
                # Never leave the rejected hop's connection checked out.
                release = getattr(response, "release_conn", None)
                if release is not None:
                    release()
                close = getattr(response, "close", None)
                if close is not None:
                    close()
                raise
            release = getattr(response, "release_conn", None)
            if release is not None:
                release()
            close = getattr(response, "close", None)
            if close is not None:
                close()
            if status in (301, 302, 303) and method != "GET":
                method = "GET"
                kwargs.pop("body", None)
            elif "body" in kwargs and not isinstance(kwargs["body"], bytes):
                raise SkillSourceError("fetch_failed", "cannot replay request body across redirect")
            current = target
        raise SkillSourceError("fetch_failed", "too many redirects")


def _git_config(timeout_seconds: int) -> ConfigDict:
    config = ConfigDict()
    config.set((b"http",), b"timeout", str(timeout_seconds).encode())
    return config


def _install_guard(client: Any, guard: FetchGuard, *, repo_url: str) -> None:
    """Attach the guard to a client; HTTP transports without one fail closed."""
    manager = getattr(client, "pool_manager", None)
    if manager is not None:
        client.pool_manager = _GuardedPoolManager(manager, guard)
        return
    if urlsplit(repo_url).scheme.lower() in {"http", "https"}:
        raise SkillSourceError("unsupported", "HTTP transport cannot be guarded")


def resolve_remote_ref(
    repo_url: str,
    ref: str,
    *,
    token: str | None = None,
    timeout_seconds: int = 300,
    max_bytes: int = 32 * 1024 * 1024,
    allowed_hosts: list[str] | None = None,
) -> str:
    """Resolve a branch/tag/SHA to the object id the server advertises."""
    clean_ref = validate_ref(ref)
    username = "x-access-token" if token else None
    guard = FetchGuard(
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
        allowed_hosts=tuple(allowed_hosts) if allowed_hosts is not None else None,
    )
    try:
        client, path = get_transport_and_path(
            repo_url,
            config=_git_config(timeout_seconds),
            username=username,
            password=token,
        )
        _install_guard(client, guard, repo_url=repo_url)
        remote_refs = client.get_refs(path.encode() if isinstance(path, str) else path)
        return _resolve_remote_ref(remote_refs.refs, clean_ref).decode("ascii")
    except SkillSourceError:
        raise
    except Exception as exc:  # noqa: BLE001 - classify, never echo raw git text
        raise _classify(exc, token) from exc


def fetch_snapshot(
    repo_url: str,
    ref: str,
    *,
    subdir: str = "",
    token: str | None = None,
    workspace_id: int,
    is_global: bool,
    limits: SourceLimits | None = None,
    commit: str | None = None,
    timeout_seconds: int = 300,
    allowed_hosts: list[str] | None = None,
) -> FetchedSnapshot:
    """Shallow-fetch one ref into a temporary bare repo and discover skills.

    ``repo_url`` must already have passed :func:`validate_repo_url` at the API
    boundary; the caller owns allowlist policy so scheduled syncs re-check it.
    ``commit`` pins the fetch to an exact 40-hex commit (staged apply/rollback).
    """
    limits = limits or SourceLimits()
    clean_ref = validate_ref(commit or ref)
    if commit is not None and not HEX_SHA.fullmatch(commit):
        raise SkillSourceError("invalid_ref", "pinned commit must be a 40-character SHA")
    clean_subdir = validate_subdir(subdir)
    username = "x-access-token" if token else None
    guard = FetchGuard(
        max_bytes=limits.max_repo_bytes,
        timeout_seconds=timeout_seconds,
        allowed_hosts=tuple(allowed_hosts) if allowed_hosts is not None else None,
    )
    with tempfile.TemporaryDirectory(prefix="mcp-gw-skill-source-") as tmp:
        repo = Repo.init_bare(tmp)
        try:
            try:
                client, path = get_transport_and_path(
                    repo_url,
                    config=_git_config(timeout_seconds),
                    username=username,
                    password=token,
                )
                _install_guard(client, guard, repo_url=repo_url)
                if commit is not None:
                    target = commit.encode("ascii")
                else:
                    remote_refs = client.get_refs(path.encode() if isinstance(path, str) else path)
                    target = _resolve_remote_ref(remote_refs.refs, clean_ref)

                def _wants(
                    _remote_refs: Mapping[Ref, ObjectID], _depth: int | None = None
                ) -> list[ObjectID]:
                    return [ObjectID(target)]

                # Shallow fetch is a wire-protocol feature; local
                # file transports (tests) cannot serve a shallow pack.
                depth = 1 if repo_url.lower().startswith("https://") else None
                client.fetch(path, repo, determine_wants=cast(Any, _wants), depth=depth)
                head_commit = _peel_to_commit(repo, target)
            except SkillSourceError:
                raise
            except Exception as exc:  # noqa: BLE001 - classify, never echo raw git text
                raise _classify(exc, token) from exc
            skills = discover_skills(
                repo,
                head_commit,
                subdir=clean_subdir,
                workspace_id=workspace_id,
                is_global=is_global,
                limits=limits,
            )
            return FetchedSnapshot(commit=head_commit.id.decode("ascii"), skills=skills)
        finally:
            repo.close()
