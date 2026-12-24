"""Models and validation for hosted HTTP skill catalogs."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PATH_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*$")
FRONTMATTER_PATTERN = re.compile(
    r"\A---[ \t]*\r?\n(?P<front>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL
)

MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024
MAX_FILES = 512
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_PATH_LENGTH = 500
SKILL_FILE = "SKILL.md"


class SkillCatalogError(ValueError):
    """Raised when a hosted skill fails validation."""


class SkillFileIn(BaseModel):
    """One auxiliary file supplied through the admin API."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=MAX_PATH_LENGTH)
    content: str


class SkillCatalogModel(BaseModel):
    """Editable portion of a hosted skill."""

    model_config = ConfigDict(extra="forbid")

    workspace_id: int
    is_global: bool = False
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)
    manifest: str
    files: list[SkillFileIn] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not NAME_PATTERN.fullmatch(value):
            raise ValueError(
                "name must be 1-64 lowercase letters, digits and single hyphens (kebab-case)"
            )
        return value

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description must not be blank")
        return value


@dataclass(frozen=True)
class SkillFile:
    """A file advertised in an HTTP skill catalog manifest."""

    path: str
    digest: str
    size: int


@dataclass(frozen=True)
class ContentFile(SkillFile):
    """A validated file with its raw content, used by the write path."""

    content: str


@dataclass(frozen=True)
class ValidatedSkill:
    """Validated editable payload plus derived metadata."""

    workspace_id: int
    is_global: bool
    name: str
    description: str
    manifest: str
    enabled: bool
    version: str
    files: tuple[SkillFile, ...]
    contents: tuple[ContentFile, ...]


def digest_of(content: str) -> str:
    """SHA-256 digest over the exact bytes the catalog serves."""
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def validate_file_path(path: str) -> str:
    """Reject any path that cannot be safely joined to a catalog URL."""
    if not path or len(path) > MAX_PATH_LENGTH:
        raise SkillCatalogError(f"file path must be 1-{MAX_PATH_LENGTH} characters")
    if path == SKILL_FILE:
        raise SkillCatalogError(f"{SKILL_FILE} is the manifest and must not be listed as a file")
    if not PATH_PATTERN.fullmatch(path):
        raise SkillCatalogError(
            "file paths must be relative, use / separators, and contain only "
            "letters, digits, dots, hyphens and underscores"
        )
    if any(part in {".", ".."} for part in path.split("/")):
        raise SkillCatalogError("file paths must not contain . or .. segments")
    return path


def _frontmatter(manifest: str) -> dict[str, object]:
    match = FRONTMATTER_PATTERN.match(manifest)
    if match is None:
        raise SkillCatalogError("SKILL.md must begin with YAML frontmatter delimited by ---")
    try:
        frontmatter = yaml.safe_load(match.group("front"))
    except yaml.YAMLError as exc:
        raise SkillCatalogError(f"invalid SKILL.md frontmatter: {exc}") from exc
    if not isinstance(frontmatter, dict):
        raise SkillCatalogError("SKILL.md frontmatter must be a YAML mapping")
    return frontmatter


def frontmatter(manifest: str) -> dict[str, object]:
    """Public wrapper over frontmatter parsing for source discovery."""
    return _frontmatter(manifest)


def validate_and_build(payload: object) -> ValidatedSkill:
    """Validate API input and compute file digests plus the catalog version."""
    if not isinstance(payload, dict):
        try:
            payload = payload.model_dump()  # type: ignore[attr-defined]
        except AttributeError as exc:
            raise SkillCatalogError("skill catalog entry must be an object") from exc
    try:
        model = SkillCatalogModel.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError
        raise SkillCatalogError(str(exc)) from exc

    frontmatter = _frontmatter(model.manifest)
    fm_name = frontmatter.get("name")
    fm_description = frontmatter.get("description")
    if not isinstance(fm_name, str) or not fm_name:
        raise SkillCatalogError("SKILL.md frontmatter name must be a non-empty string")
    if fm_name != model.name:
        raise SkillCatalogError(
            f"SKILL.md frontmatter name {fm_name!r} must match skill name {model.name!r}"
        )
    if not isinstance(fm_description, str) or not fm_description:
        raise SkillCatalogError("SKILL.md frontmatter description must be a non-empty string")
    if fm_description != model.description:
        raise SkillCatalogError("SKILL.md frontmatter description must match the skill description")

    if len(model.files) + 1 > MAX_FILES:
        raise SkillCatalogError(f"a skill may contain at most {MAX_FILES} files including SKILL.md")

    contents = [
        ContentFile(
            path=SKILL_FILE,
            content=model.manifest,
            digest=digest_of(model.manifest),
            size=len(model.manifest.encode("utf-8")),
        )
    ]
    seen_paths = {SKILL_FILE}
    for file in model.files:
        path = validate_file_path(file.path)
        if path in seen_paths:
            raise SkillCatalogError(f"duplicate skill file path {path!r}")
        seen_paths.add(path)
        contents.append(
            ContentFile(
                path=path,
                content=file.content,
                digest=digest_of(file.content),
                size=len(file.content.encode("utf-8")),
            )
        )

    total_bytes = sum(item.size for item in contents)
    if total_bytes > MAX_TOTAL_BYTES:
        raise SkillCatalogError(
            f"skill contents exceed the {MAX_TOTAL_BYTES} byte limit ({total_bytes} bytes)"
        )

    contents.sort(key=lambda item: item.path)
    files = tuple(SkillFile(path=f.path, digest=f.digest, size=f.size) for f in contents)
    canonical = json.dumps(
        [{"path": f.path, "digest": f.digest, "size": f.size} for f in files],
        sort_keys=True,
        separators=(",", ":"),
    )
    version = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return ValidatedSkill(
        workspace_id=model.workspace_id,
        is_global=model.is_global,
        name=model.name,
        description=model.description,
        manifest=model.manifest,
        enabled=model.enabled,
        version=version,
        files=files,
        contents=tuple(contents),
    )
