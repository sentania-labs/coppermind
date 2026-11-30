"""Two kinds of settings, kept apart on purpose.

Product settings are the operator's: folder names, intervals, the sync plan,
limits. They live in `/data/state/settings.yaml`, they ship with the working
defaults below, and Admin edits them. Nothing has to be hand populated for a
fresh install to run.

Wiring is the deployer's: ports, hostnames, and the paths of the files that
hold credentials. Wiring comes from `COPPERMIND_` environment variables and
never from `settings.yaml`, because it differs between compose and Kubernetes
while the product settings do not. No credential is ever an environment value;
the environment names the file that holds one.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

from coppermind.naming import sanitize_folder
from coppermind.statefiles import RevisionConflict, StateStore

MIB = 1024 * 1024

SyncPlan = Literal["standard", "plus"]


# A name like example.org: dotted labels of letters, digits and hyphens.
DOMAIN_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def clean_domains(items: list[Any]) -> list[str]:
    """Email domains as written, lowercase and without a leading @, each once. Raises
    ValueError naming the first that is not a domain."""
    found: list[str] = []
    for item in items:
        domain = str(item).strip().lower().removeprefix("@").rstrip(".")
        if not DOMAIN_NAME.fullmatch(domain):
            raise ValueError(f"{str(item).strip()!r} is not an email domain")
        if domain not in found:
            found.append(domain)
    return found


class GeneralSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(
        default="America/Chicago", description="Timezone for local dates and scheduled work."
    )
    work_domains: list[str] = Field(
        default_factory=list,
        description=(
            "Email domains of the owner's own organisation. A note whose people are all on "
            "these is internal."
        ),
    )
    personal_domains: list[str] = Field(
        default_factory=list,
        description=(
            "Email domains the owner uses for personal mail. A note whose people are only "
            "on these is personal."
        ),
    )

    @field_validator("work_domains", "personal_domains", mode="before")
    @classmethod
    def clean_domains(cls, value: object) -> object:
        return clean_domains(value) if isinstance(value, list) else value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class NotesSettings(BaseModel):
    """Folder layout of the notes filesystem. Every name is renameable."""

    model_config = ConfigDict(extra="forbid")

    notes_folder: str = Field(
        default="Notes",
        description=(
            "Reviewed notes are filed under a folder named for their type, "
            "then year and month, like work/2026/2026-04/. "
            "This folder is used when a note has no usable type."
        ),
    )
    review_folder: str = Field(default="Review", description="Folder for notes awaiting review.")
    trash_folder: str = Field(default="_Trash", description="Folder for deleted notes.")
    sources_folder: str = Field(
        default="_Sources",
        description=(
            "Folder for generated source projections. Renaming it after sources exist "
            "strands existing projections; move them deliberately before changing it."
        ),
    )
    artifacts_folder: str = Field(
        default="Artifacts",
        description=(
            "Folder for artifacts, the files and links handed in beside notes, filed by "
            "year and month of the day they were received. The file itself sits here; its "
            "extracted record never does."
        ),
    )
    attachments_folder: str = Field(
        default="_Attachments",
        description=(
            "Legacy folder for filed attachments. Files found here are moved into the "
            "artifacts folder and registered as artifacts; nothing new is written here."
        ),
    )
    journal_folder: str = Field(default="Journal", description="Folder for journal notes.")
    dated_types: list[str] = Field(
        default_factory=lambda: ["work", "journal"],
        description="Note types whose filenames start with a date.",
    )

    @field_validator("notes_folder")
    @classmethod
    def validate_notes_folder(cls, value: str) -> str:
        """Refuse a notes root the Store would rewrite or hide."""
        portable = sanitize_folder(value)
        if not portable or any(part.startswith(".") for part in portable.split("/")):
            raise ValueError(
                f"{value!r} names no usable folder; give a portable relative folder name"
            )
        if portable != value:
            raise ValueError(
                f"{value!r} is written to the notes filesystem as {portable!r}; "
                f"configure {portable!r} directly"
            )
        return value

    @model_validator(mode="after")
    def validate_notes_folder_does_not_collide(self) -> NotesSettings:
        notes_root = sanitize_folder(self.notes_folder).casefold()
        reserved = (
            ("review_folder", self.review_folder),
            ("trash_folder", self.trash_folder),
            ("sources_folder", self.sources_folder),
            ("attachments_folder", self.attachments_folder),
            ("artifacts_folder", self.artifacts_folder),
            ("journal_folder", self.journal_folder),
            ("Dropbox", "Dropbox"),
        )
        for label, candidate in reserved:
            other = sanitize_folder(candidate).casefold()
            if not other:
                continue
            if (
                notes_root == other
                or notes_root.startswith(f"{other}/")
                or other.startswith(f"{notes_root}/")
            ):
                raise ValueError(
                    f"notes.notes_folder ({self.notes_folder!r}) must not collide with "
                    f"reserved root {candidate!r} ({label})"
                )
        return self

    @field_validator("artifacts_folder")
    @classmethod
    def validate_artifacts_folder(cls, value: str) -> str:
        """A portable folder name, spelled the way the notes filesystem will hold it."""
        portable = sanitize_folder(value)
        if not portable:
            raise ValueError(f"{value!r} names no folder; give the artifacts folder a name")
        if portable != value:
            raise ValueError(
                f"{value!r} is written to the notes filesystem as {portable!r}; configure that"
            )
        return value

    @field_validator("sources_folder")
    @classmethod
    def validate_sources_folder(cls, value: str) -> str:
        """Refuse a name the Store and the Git helper would resolve differently.

        The Store writes projections to the name as configured, and the Git
        helper, which carries none of this package, excludes that same name as
        it is given. A value either of them would spell differently would put
        every generated transcript into Git history, so it is refused here
        rather than accepted and split.
        """
        portable = sanitize_folder(value)
        if not portable:
            raise ValueError(
                f"{value!r} names no folder, so the Store would write projections into the notes "
                "filesystem root while the Git helper kept excluding the folder it last "
                "accepted; give a folder name the two can both hold"
            )
        if portable != value:
            raise ValueError(
                f"{value!r} is written to the notes filesystem as {portable!r}, and the Git "
                f"exclusion uses the name as given; the two must match, so configure "
                f"{portable!r}"
            )
        return value


class ReconcileSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scan_interval_s: int = Field(default=60, ge=1, description="Seconds between filesystem scans.")
    quiet_period_s: int = Field(
        default=30, ge=0, description="Seconds a file must remain quiet before adoption."
    )
    # Local wall clock, in the timezone under `general`. The reconciler reads
    # this every interval, so it is checked here rather than where it is used.
    full_rehash_daily_at: str = Field(
        default="03:30",
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
        description="Local time for the daily full rehash, in HH:MM format.",
    )
    excluded_folders: list[str] = Field(
        default_factory=lambda: ["Templates", "_Templates"],
        description=(
            "Folders the reconciler reads but never adopts. "
            "A file in one of these folders is still followed if it carries "
            "a known identity, but is never given a new identity."
        ),
    )
    excluded_patterns: list[str] = Field(
        default_factory=lambda: [
            "*.excalidraw.md",
            "*.canvas",
            "*.kanban.md",
        ],
        description=(
            "Glob patterns for files the reconciler never adopts. "
            "Patterns with / match the relative path; others match the file name. "
            "Files matching these patterns "
            "are still followed if they carry a known identity. "
            "Frontmatter keys excalidraw-plugin and kanban-plugin always exclude adoption."
        ),
    )

    @field_validator("excluded_folders")
    @classmethod
    def validate_excluded_folders(cls, values: list[str]) -> list[str]:
        for value in values:
            parts = value.rstrip("/").split("/")
            if any(part in {"", ".", ".."} for part in parts) or "\\" in value:
                raise ValueError("excluded folders must be relative paths within the notes root")
        return values

    @field_validator("excluded_patterns")
    @classmethod
    def validate_excluded_patterns(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("excluded patterns must not be blank")
        return values


class GitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Enable Git history.")
    debounce_s: int = Field(
        default=60, ge=1, description="Seconds to wait after an edit before committing."
    )
    poll_interval_s: int = Field(
        default=300, ge=1, description="Seconds between remote polling attempts."
    )
    identity_name: str = Field(default="Coppermind", description="Name used for Git commits.")
    identity_email: str = Field(
        default="coppermind@localhost",
        description="Email identity used for Git commits, not an operator login.",
    )
    gc_auto: bool = Field(default=True, description="Allow automatic Git garbage collection.")

    @field_validator("identity_name", "identity_email")
    @classmethod
    def validate_identity(cls, value: str, info: ValidationInfo) -> str:
        if not value.strip():
            raise ValueError(f"git.{info.field_name} must not be blank")
        return value


class SyncSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: SyncPlan = Field(
        default="standard", description="Obsidian Sync plan used to derive size limits."
    )
    # Null uses the selected plan's limits. Explicit overrides remain available.
    max_file_bytes: int | None = Field(
        default=None, description="File size limit in bytes; null uses the plan limit."
    )
    max_total_bytes: int | None = Field(
        default=None, description="Total size limit in bytes; null uses the plan limit."
    )
    device_name: str = Field(
        default="coppermind-server", description="Device name shown by Obsidian Sync."
    )
    mode: Literal["bidirectional", "pull-only", "mirror-remote"] = Field(
        default="bidirectional", description="Sync direction mode."
    )
    conflict_strategy: Literal["merge", "conflict"] = Field(
        default="merge", description="How sync resolves conflicting edits."
    )
    excluded_folders: list[str] = Field(
        default_factory=lambda: ["_Trash"],
        description="Folders excluded from syncing, as a JSON array.",
    )
    companion_auto_update: bool = Field(
        default=True,
        description=(
            "When Coppermind starts on a new version and the Obsidian companion is already in "
            "the vault but out of date, replace it. Never adds a companion where none exists."
        ),
    )
    file_types: list[Literal["image", "audio", "video", "pdf", "unsupported"]] = Field(
        default=["image", "audio", "video", "pdf", "unsupported"],
        min_length=1,
        description="Attachment types to sync, as a JSON array.",
    )
    sync_configs: list[
        Literal[
            "app",
            "appearance",
            "appearance-data",
            "hotkey",
            "core-plugin",
            "core-plugin-data",
            "community-plugin",
            "community-plugin-data",
        ]
    ] = Field(
        default_factory=list, description="Configuration categories to sync, as a JSON array."
    )

    @field_validator("excluded_folders")
    @classmethod
    def validate_excluded_folders(cls, value: list[str]) -> list[str]:
        for folder in value:
            if (
                not folder
                or folder.startswith("/")
                or "\\" in folder
                or any(part in {"", ".", ".."} for part in folder.split("/"))
                or any(c in folder for c in ",\r\n\0")
            ):
                raise ValueError("Excluded folders must be relative vault paths without commas")
        return list(dict.fromkeys(value))

    @field_validator("device_name")
    @classmethod
    def validate_device_name(cls, value: str) -> str:
        if not value.strip() or any(c in value for c in "\r\n\0"):
            raise ValueError("sync.device_name must be a nonempty single line")
        return value

    @property
    def file_limit_bytes(self) -> int:
        """Resolve the per-file ceiling from the plan unless explicitly overridden."""
        if self.max_file_bytes is not None:
            return self.max_file_bytes
        return (5 if self.plan == "standard" else 200) * MIB

    @property
    def total_limit_bytes(self) -> int:
        """Resolve the base plan storage; Plus add-ons use the existing override."""
        if self.max_total_bytes is not None:
            return self.max_total_bytes
        return (1 if self.plan == "standard" else 10) * 1024 * MIB


class CuratorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Enable automatic filing.")
    sweep_interval_s: int = Field(default=300, description="Seconds between filing sweeps.")
    inbox_only: bool = Field(default=True, description="Restrict filing to the inbox.")


class IndexerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Enable search indexing.")
    language: str = Field(default="english", description="Language used for text search.")
    reconcile_interval_s: int = Field(
        default=600, description="Seconds between index reconciliation passes."
    )


class EventSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention_days: int = Field(default=7, description="Days to retain events.")
    poll_fallback_s: int = Field(default=5, description="Seconds between fallback event polls.")


class LimitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendar_max_events: int = Field(
        default=50000,
        ge=1,
        le=500000,
        description="Maximum event records retained across all calendars.",
    )
    calendar_import_memory_mib: int = Field(
        default=1024,
        ge=128,
        le=2048,
        description=(
            "Calendar parser address-space ceiling in MiB; about 40x the expanded export "
            "size. Size the store above this."
        ),
    )
    ingest_max_bytes: int = Field(
        default=25 * MIB, gt=0, description="Maximum ingest payload in bytes."
    )
    artifact_max_bytes: int = Field(
        default=10 * MIB,
        ge=1,
        description=(
            "Maximum artifact file in bytes accepted inline. A larger upload is refused "
            "with 413 and goes through the staged upload path instead."
        ),
    )
    staged_max_bytes: int = Field(
        default=1024 * MIB,
        ge=1,
        description=(
            "Maximum staged file in bytes accepted by the staged upload path. A reservation "
            "declaring more is refused at once, and a body that passes it is refused with 413 "
            "before it is stored."
        ),
    )
    # Null marks this override as unset. Kept so a settings file written before
    # artifacts existed still loads; artifact_max_bytes is the live ceiling.
    attachment_max_bytes: int | None = Field(
        default=None,
        description="Legacy attachment ceiling; superseded by artifact_max_bytes.",
    )


class AdminSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_hours: int = Field(
        default=12, ge=1, le=24 * 365, description="Hours before a signed Admin session expires."
    )


class ProductSettings(BaseModel):
    """The whole of `settings.yaml`, with the defaults a fresh install runs on."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, description="Settings format version.")
    general: GeneralSettings = Field(
        default_factory=GeneralSettings, description="General product settings."
    )
    notes: NotesSettings = Field(
        default_factory=NotesSettings, description="Notes filesystem layout."
    )
    reconcile: ReconcileSettings = Field(
        default_factory=ReconcileSettings, description="Reconciliation schedule."
    )
    git: GitSettings = Field(default_factory=GitSettings, description="Git history settings.")
    sync: SyncSettings = Field(default_factory=SyncSettings, description="Obsidian Sync settings.")
    curator: CuratorSettings = Field(
        default_factory=CuratorSettings, description="Automatic filing settings."
    )
    indexer: IndexerSettings = Field(
        default_factory=IndexerSettings, description="Search indexing settings."
    )
    events: EventSettings = Field(
        default_factory=EventSettings, description="Event processing settings."
    )
    limits: LimitSettings = Field(default_factory=LimitSettings, description="Payload limits.")
    admin: AdminSettings = Field(
        default_factory=AdminSettings, description="Admin session settings."
    )


def read_settings(store: StateStore) -> ProductSettings:
    """The one way `settings.yaml` becomes ProductSettings, for every reader."""
    body = dict(store.read("settings").body)
    body.pop("revision", None)
    # A file written by an earlier release may still carry a section that no longer exists.
    for key in RETIRED_SETTINGS:
        body.pop(key, None)
    return ProductSettings.model_validate(body)


# Sections an earlier release wrote that no longer exist. `retention` was the keep time for
# deleted items.
RETIRED_SETTINGS = ("retention",)


def drop_retired_settings(store: StateStore) -> bool:
    """Take a retired section out of `settings.yaml`. True when the file changed."""
    for _ in range(3):
        try:
            state = store.read("settings")
        except FileNotFoundError:
            return False
        body = dict(state.body)
        if not any(key in body for key in RETIRED_SETTINGS):
            return False
        for key in RETIRED_SETTINGS:
            body.pop(key, None)
        try:
            store.write("settings", body, if_revision=state.revision)
        except RevisionConflict:
            continue
        return True
    return False


def default_settings() -> ProductSettings:
    """The settings a fresh install runs with."""
    return ProductSettings()


class Wiring(BaseSettings):
    """Deployment wiring. Every value has a default that works on compose."""

    model_config = SettingsConfigDict(env_prefix="COPPERMIND_", extra="ignore")

    data_dir: Path = Path("/data")
    # Where the API and the workers reach the store.
    store_url: str = "http://store:8081"
    store_timeout_s: float = 30.0

    # PostgreSQL. Supply `database_url` to point at a database you already run;
    # otherwise the parts below are assembled with the password read from
    # `db_password_file`, so the password is never an environment value.
    database_url: str | None = None
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "coppermind"
    db_user: str = "coppermind"
    db_password_file: Path = Path("/run/coppermind/postgres/postgres-password")

    internal_token_file: Path = Path("/run/coppermind/internal/internal-token")
    default_api_key_file: Path = Path("/run/coppermind/api/default-api-key")

    # Where a person's own devices and apps reach this server. The companion in Obsidian is
    # given `public_url`, and the setup link bootstrap prints starts with `admin_url`.
    public_url: str = "http://127.0.0.1:8080"
    admin_url: str = "http://127.0.0.1:8082"
    # Set for one start to be shown a new Admin setup link: how a forgotten Admin password
    # is reset, from the server itself. Notes and settings are not affected.
    admin_new_setup_link: bool = False

    log_level: str = "INFO"

    # The image build stamps the tag it built from here. A checkout run
    # straight from the working tree leaves it unset and reports the package
    # version instead, so neither form claims to be something it is not.
    build_version: str | None = None

    # Ownership the bootstrap one-shot applies. Every Coppermind image runs
    # as uid 1000 so the store, the Git helper and the sync client can all
    # write the same volume.
    run_uid: int = 1000
    run_gid: int = 1000

    def running_version(self, package_version: str) -> str:
        """The version a service reports on `/healthz` and in its OpenAPI document."""
        return self.build_version or package_version

    @property
    def notes_dir(self) -> Path:
        return self.data_dir / "notes"

    @property
    def sources_dir(self) -> Path:
        return self.data_dir / "sources"

    @property
    def artifacts_dir(self) -> Path:
        """The immutable artifact archive, beside the source bundles."""
        return self.data_dir / "artifacts"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"

    def read_internal_token(self) -> str:
        return self.internal_token_file.read_text(encoding="utf-8").strip()

    def _password(self) -> str:
        return self.db_password_file.read_text(encoding="utf-8").strip()

    def database_url_for(self, driver: str) -> str:
        """Return the SQLAlchemy URL for `driver` ("asyncpg" or "psycopg").

        A supplied `database_url` carries no password. Its driver is replaced
        and the credential file supplies the password for every database.
        """
        if self.database_url:
            url = make_url(self.database_url)
            if url.password is not None:
                raise ValueError(
                    "COPPERMIND_DATABASE_URL must not contain a password; "
                    "use COPPERMIND_DB_PASSWORD_FILE"
                )
            if url.username is None:
                raise ValueError("COPPERMIND_DATABASE_URL must include a database user")
            url = url.set(
                drivername=f"{url.get_backend_name()}+{driver}", password=self._password()
            )
        else:
            url = URL.create(
                drivername=f"postgresql+{driver}",
                username=self.db_user,
                password=self._password(),
                host=self.db_host,
                port=self.db_port,
                database=self.db_name,
            )
        return url.render_as_string(hide_password=False)
