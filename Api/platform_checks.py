"""The superadmin view of the isolated assessment executor's shared journal."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, ValidationError

RunId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
OperationId = Annotated[str, StringConstraints(
    pattern=r"^(?:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|op-[0-9]{10,16}-[a-f0-9]{1,24})$",
)]
Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Profile = Literal["first", "assessment"]
StageName = Literal["first_case_started", "assessment_situation_closed", "collection_closed",
                    "results_ready", "report_opened"]
Status = Literal["queued", "running", "stopping", "stopped", "succeeded", "failed", "incomplete"]
ACTIVE = {"queued", "running", "stopping"}
WORKER_TTL = 20
FIRST_LIMITS = {"actions": 120, "visuals": 40, "deadline_seconds": 1200, "no_progress_seconds": 900}
ASSESSMENT_LIMITS = {"driver_steps": 600, "steps_per_situation": 100, "deadline_seconds": 240,
                     "no_progress_seconds": 120}


def now() -> datetime:
    return datetime.now(timezone.utc)


def commands_enabled() -> bool:
    return os.environ.get("P4K_PLATFORM_CHECKS_COMMANDS") == "1"


class Release(BaseModel):
    id: int = Field(gt=0)
    code: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    definition_checksum: Hash
    assessment_configuration_id: int = Field(gt=0)
    catalog_version_id: int = Field(gt=0)
    source_sha256: Hash

    def matches(self, program: dict) -> bool:
        return all(program.get(key) == value for key, value in self.model_dump(
            exclude={"source_sha256"}).items())


class Stage(BaseModel):
    stage: StageName
    cycle_id: UUID
    assessment_situation_id: UUID | None = None
    session_id: UUID | None = None
    c46_revision_id: UUID | None = None
    results_revision_id: UUID | None = None
    report_id: UUID | None = None
    report_revision_no: int | None = None


class PathBudget(BaseModel):
    actions_used: int = Field(ge=0)
    actions_limit: int = Field(gt=0)
    visuals_used: int = Field(ge=0)
    visuals_limit: int = Field(gt=0)


class CheckRun(BaseModel):
    contract: Literal["platform-check-run/1"] = "platform-check-run/1"
    run_id: RunId
    profile: Profile | None = None
    status: Status
    operation_id: OperationId | None = None
    release: Release | None = None
    requested_at: AwareDatetime | None = None
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    code_sha: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")] | None = None
    execution_contract: Literal["assessment-first-case/1.1", "assessment-execution-contour/2"] | None = None
    mode: Literal["controlled", "real-provider"] | None = None
    stages: list[Stage] = Field(default_factory=list, max_length=32)
    assessment_answers: int | None = None
    path_budget: PathBudget | None = None
    cleanup: Literal["verified", "absent", "needs_review", "not_needed", "unknown"] = "unknown"
    reason: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_]{1,80}$")] | None = None


class Executor(BaseModel):
    checked_at: AwareDatetime
    assessment: bool = False
    first_release: Release | None = None


class CheckError(Exception):
    def __init__(self, code: str, status: int = 503):
        super().__init__(code)
        self.status = status


def complete_stages(run: CheckRun) -> bool:
    names = [item.stage for item in run.stages]
    if not run.started_at or not run.finished_at or run.cleanup != "verified" or not run.mode:
        return False
    if run.profile == "first":
        return (run.execution_contract == "assessment-first-case/1.1" and names == ["first_case_started"]
                and run.assessment_answers == 0 and bool(run.stages[0].assessment_situation_id))
    if (run.profile != "assessment" or run.execution_contract != "assessment-execution-contour/2"
            or names[:1] != ["first_case_started"] or names[-3:] != ["collection_closed", "results_ready", "report_opened"]
            or len(names) < 5 or set(names[1:-3]) != {"assessment_situation_closed"}):
        return False
    start, *_, close, results, report = run.stages
    return (len({item.cycle_id for item in run.stages}) == 1
            and bool(start.assessment_situation_id and close.c46_revision_id and report.report_id)
            and bool(results.results_revision_id and results.results_revision_id == report.results_revision_id)
            and bool(report.report_revision_no and report.report_revision_no > 0))


def _read_file(path: Path, limit: int = 2_000_000) -> bytes:
    # The configured journal is private to the application and the executor.
    # Refuse symlinks, device files and unexpectedly large inputs even there.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("CHECK_FILE_NOT_REGULAR")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("CHECK_FILE_TOO_LARGE")
    return data


def save_file(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


class CheckJournal:
    def __init__(self, root: Path):
        self.root = root
        self.runs = root / "runs"
        self.sources = root / "sources"

    @classmethod
    def configured(cls) -> CheckJournal:
        root = Path(os.environ.get("P4K_PLATFORM_CHECKS_DIR") or "")
        journal = cls(root)
        if not root.is_absolute() or not journal.runs.is_dir() or journal.runs.is_symlink():
            raise CheckError("CHECK_SOURCE_UNAVAILABLE")
        return journal

    def initialize(self) -> None:
        self.runs.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.sources.mkdir(mode=0o700, exist_ok=True)

    @contextmanager
    def lock(self, name="journal", *, nonblocking=False):
        fd = os.open(self.root / f".{name}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+b") as stream:
            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            fcntl.flock(stream, flags)
            yield

    def put(self, run: CheckRun) -> None:
        save_file(self.runs / f"{run.run_id}.json", run.model_dump_json().encode())

    def get(self, run_id: str) -> CheckRun:
        try:
            incomplete = CheckRun(run_id=run_id, status="incomplete", reason="RECEIPT_INCOMPLETE")
        except ValidationError:
            raise CheckError("CHECK_RUN_NOT_FOUND", 404) from None
        try:
            run = CheckRun.model_validate_json(_read_file(self.runs / f"{run_id}.json"))
        except FileNotFoundError:
            raise CheckError("CHECK_RUN_NOT_FOUND", 404) from None
        except (ValueError, OSError):
            return incomplete
        return run if run.run_id == run_id else incomplete

    def list(self) -> list[CheckRun]:
        try:
            files = list(self.runs.iterdir())
        except OSError:
            raise CheckError("CHECK_SOURCE_UNAVAILABLE") from None
        runs = []
        for path in files:
            if path.suffix != ".json":
                continue
            try:
                runs.append(self.get(path.stem))
            except CheckError as error:
                if error.status != 404:
                    raise
        return sorted(runs, key=lambda run: (
            run.requested_at or run.started_at or datetime.min.replace(tzinfo=timezone.utc), run.run_id),
            reverse=True)

    def operation(self, operation_id: OperationId) -> CheckRun | None:
        return next((run for run in self.list() if run.operation_id == operation_id), None)

    def source_verified(self, release: Release) -> bool:
        if self.sources.is_symlink():
            return False
        try:
            data = _read_file(self.sources / f"{release.source_sha256}.json")
            return (hashlib.sha256(data).hexdigest() == release.source_sha256
                    and release.matches(json.loads(data)["program"]))
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            return False

    def release_sources(self) -> list[Release]:
        if not self.sources.is_dir() or self.sources.is_symlink():
            return []
        releases = []
        for file in sorted(self.sources.glob("*.ref.json")):
            try:
                release = Release.model_validate_json(_read_file(file))
            except (ValueError, OSError):
                continue
            if file.name == f"{release.source_sha256}.ref.json":
                releases.append(release)
        return releases

    def executor(self) -> Executor | None:
        try:
            worker = Executor.model_validate_json(_read_file(self.root / "executor.json"))
        except (ValueError, OSError):
            return None
        return worker if 0 <= (now() - worker.checked_at).total_seconds() <= WORKER_TTL else None

    def availability(self, profile: Profile, published: list[dict]) -> dict:
        worker = self.executor()
        release = worker.first_release if worker and profile == "first" else None
        ready = bool(worker and (worker.assessment if profile == "assessment" else
                     release and any(release.matches(program) for program in published)
                     and self.source_verified(release)))
        enabled = commands_enabled()
        return {
            "start_available": enabled and ready,
            "limits": FIRST_LIMITS if profile == "first" else ASSESSMENT_LIMITS,
            "release": release,
            "reason": "COMMANDS_DISABLED" if worker and not enabled else
                      "FIRST_SOURCE_REQUIRED" if worker and profile == "first" and not ready else "EXECUTOR_REQUIRED",
        }

    def public(self, run: CheckRun, worker_available: bool) -> dict:
        data = run.model_dump(mode="json", exclude={"operation_id"})
        data["source_verified"] = self.source_verified(run.release) if run.release else None
        if run.status == "succeeded":
            if not complete_stages(run):
                data.update(status="incomplete", reason="RECEIPT_INCOMPLETE", stages=[])
            elif run.release and not data["source_verified"]:
                data.update(status="incomplete", reason="SOURCE_RECEIPT_UNVERIFIED")
        if not data["stages"]:
            data["assessment_answers"] = None
        data["stop_available"] = run.status in {"queued", "running"} and worker_available
        if run.status in ACTIVE and self.executor() is None:
            data["reason"] = "EXECUTOR_UNAVAILABLE"
        return data

    def start(self, profile: Profile, operation_id: OperationId, published: list[dict]) -> CheckRun:
        try:
            with self.lock():
                runs = self.list()
                existing = next((run for run in runs if run.operation_id == operation_id), None)
                if existing:
                    if existing.profile != profile:
                        raise CheckError("CHECK_OPERATION_CONFLICT", 409)
                    return existing
                available = self.availability(profile, published)
                if not available["start_available"]:
                    raise CheckError("CHECK_EXECUTOR_UNAVAILABLE")
                if any(run.status in ACTIVE for run in runs):
                    raise CheckError("CHECK_EXECUTOR_BUSY", 409)
                run = CheckRun(run_id=uuid4().hex, profile=profile, status="queued", mode="controlled",
                               operation_id=operation_id, requested_at=now(), release=available["release"])
                self.put(run)
                return run
        except OSError:
            raise CheckError("CHECK_COMMAND_STORE_UNAVAILABLE") from None

    def stop(self, run_id: str) -> CheckRun:
        try:
            with self.lock():
                run = self.get(run_id)
                if run.status not in {"queued", "running"}:
                    return run
                if not commands_enabled() or not self.executor():
                    raise CheckError("CHECK_EXECUTOR_UNAVAILABLE")
                if run.status == "queued":
                    run.status, run.cleanup, run.finished_at = "stopped", "not_needed", now()
                else:
                    run.status = "stopping"
                run.reason = "OPERATOR_STOP"
                self.put(run)
                return run
        except OSError:
            raise CheckError("CHECK_COMMAND_STORE_UNAVAILABLE") from None


def program_choices(journal: CheckJournal | None, programs: list[dict]) -> list[dict]:
    sources = journal.release_sources() if journal else []
    choices = []
    for program in programs:
        matches = [release for release in sources if release.matches(program)]
        verified = [release.source_sha256 for release in matches if journal.source_verified(release)]
        compatibility = ("compatible" if verified else "source_unavailable" if not journal or matches
                         else "different_profile")
        choices.append({"id": program["id"], "name": program["name"], "code": program["code"],
                        "version": program["version"], "definition_checksum": program["definition_checksum"],
                        "compatibility": compatibility, "source_checksums": verified})
    return choices
