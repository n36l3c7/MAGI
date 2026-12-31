"""Backup, verify and restore: archive format, encryption and refusals.

No PostgreSQL and no client programs needed: the dump is a fake file and the database
side is patched. ``test_backup_integration`` does the real thing.
"""

import io
import json
import os
import subprocess
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from magi import cli, main
from magi.backup import archive, crypto, database, guard, service
from magi.backup.errors import BackupError
from magi.config import get_settings

PASSPHRASE = b"a long backup passphrase"
DUMP = b"PGDMP fake dump " * 400
FILES = {"aa/bb/one": b"first original" * 300, "cc/dd/two": b"", "cc/dd/three": os.urandom(5000)}


@pytest.fixture(autouse=True)
def cheap_crypto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "SCRYPT_LOG2_N", 10)
    monkeypatch.setattr(crypto, "CHUNK_SIZE", 1024)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    for name, content in FILES.items():
        path = root / "originals" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (root / "originals" / "aa" / ".upload-partial").write_bytes(b"half")
    (root / "models").mkdir()
    (root / "models" / "weights").write_bytes(b"not backed up")
    monkeypatch.setattr(get_settings(), "data_dir", root)
    return root


@dataclass
class FakeDatabase:
    head: str | None = "0012"
    empty: bool = True
    restored: bytes | None = None
    clean: bool | None = None
    keep_pending: bool | None = None
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    fake = FakeDatabase()

    def _restore(program: str, source: Path, *, clean: bool) -> None:
        fake.restored, fake.clean = source.read_bytes(), clean

    monkeypatch.setattr(database, "find_program", lambda name, given: name)
    monkeypatch.setattr(database, "current_head", lambda: fake.head)
    monkeypatch.setattr(database, "original_paths", lambda: {f"originals/{n}" for n in FILES})
    monkeypatch.setattr(database, "is_empty", lambda: fake.empty)
    monkeypatch.setattr(database, "dump", lambda program, target: target.write_bytes(DUMP))
    monkeypatch.setattr(database, "restore", _restore)
    monkeypatch.setattr(database, "refuse_other_clients", lambda: None)

    def _record(action: str, details: dict[str, Any]) -> None:
        fake.events.append((action, dict(details)))

    def _revoke(action: str, details: dict[str, Any], *, keep_pending: bool) -> database.Finished:
        _record(action, details)
        fake.keep_pending = keep_pending
        closed = {
            "answers": 4,
            "approved_calls": 2,
            "session_approvals": 3,
            "mails": 5,
            "recovery_links": 6,
            "purges_postponed": 7,
        }
        closed = {} if keep_pending else closed
        return database.Finished({"login_sessions": 2, "api_keys": 1}, closed)

    monkeypatch.setattr(database, "record_event", _record)
    monkeypatch.setattr(database, "revoke_and_record", _revoke)
    return fake


def make(tmp_path: Path, passphrase: bytes | None, name: str = "b.tar") -> Path:
    out = tmp_path / name
    service.create(out, passphrase=passphrase)
    return out


def members(path: Path) -> list[tuple[tarfile.TarInfo, bytes]]:
    with tarfile.open(path) as tar:
        return [(m, tar.extractfile(m).read() if m.isreg() else b"") for m in tar]  # type: ignore[union-attr]


def rebuild(path: Path, items: list[tuple[tarfile.TarInfo, bytes]]) -> None:
    with tarfile.open(path, "w") as tar:
        for info, body in items:
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))


def originals_of(root: Path) -> dict[str, bytes]:
    base = root / "originals"
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()}


@pytest.mark.parametrize("passphrase", [None, PASSPHRASE])
def test_round_trip(
    tmp_path: Path,
    data_dir: Path,
    fake_db: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    passphrase: bytes | None,
) -> None:
    out = make(tmp_path, passphrase)
    manifest = service.verify(out, passphrase=passphrase)
    assert manifest.alembic_head == "0012" and manifest.dump.size == len(DUMP)
    assert set(manifest.files) == {f"data/originals/{n}" for n in FILES}
    assert out.read_bytes().startswith(crypto.MAGIC) is (passphrase is not None)

    target = tmp_path / "other"
    (target / "models").mkdir(parents=True)
    (target / "models" / "kept").write_bytes(b"x")
    monkeypatch.setattr(get_settings(), "data_dir", target)
    done = service.restore(out, passphrase=passphrase)
    assert fake_db.restored == DUMP and fake_db.clean is False
    assert originals_of(target) == FILES
    assert done.needs_upgrade and done.code_head != "0012"
    assert sorted(p.name for p in target.iterdir()) == ["models", "originals"]
    assert not list(tmp_path.glob(".magi-backup-*"))


def test_force_replaces_originals(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, None)
    (data_dir / "originals" / "extra").write_bytes(b"later upload")
    fake_db.empty = False
    service.restore(out, passphrase=None, force=True)
    assert fake_db.clean is True
    assert originals_of(data_dir) == FILES
    assert sorted(p.name for p in data_dir.iterdir()) == ["models", "originals"]


def assert_refused(
    source: Path, fake_db: FakeDatabase, data_dir: Path, match: str, **kw: Any
) -> None:
    before = originals_of(data_dir)
    kw.setdefault("passphrase", None)
    with pytest.raises(BackupError, match=match):
        service.restore(source, **kw)
    assert fake_db.restored is None
    assert originals_of(data_dir) == before
    assert not list(data_dir.glob(".restore-*"))


def test_non_empty_database_refused(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, None)
    fake_db.empty = False
    assert_refused(out, fake_db, data_dir, "database is not empty")


def test_non_empty_data_directory_refused(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase
) -> None:
    assert_refused(make(tmp_path, None), fake_db, data_dir, "is not empty")


@pytest.mark.parametrize("head", ["9999", "abcdef"])
def test_unknown_or_newer_head_refused(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, head: str
) -> None:
    fake_db.head = head
    out = make(tmp_path, None)
    assert_refused(out, fake_db, data_dir, "unknown to this version", force=True)


def test_force_refuses_a_newer_target(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase
) -> None:
    out = make(tmp_path, None)
    fake_db.head, fake_db.empty = "0013", False
    assert_refused(out, fake_db, data_dir, "newer than the archive", force=True)


def test_wrong_passphrase(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, PASSPHRASE)
    with pytest.raises(BackupError, match="wrong passphrase"):
        service.verify(out, passphrase=b"not it")
    assert_refused(out, fake_db, data_dir, "wrong passphrase", passphrase=b"not it", force=True)


def test_passphrase_must_match_the_kind_of_archive(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase
) -> None:
    with pytest.raises(BackupError, match="is encrypted"):
        service.verify(make(tmp_path, PASSPHRASE), passphrase=None)
    with pytest.raises(BackupError, match="not encrypted"):
        service.verify(make(tmp_path, None, "plain.tar"), passphrase=PASSPHRASE)


def test_truncation_at_every_chunk_boundary(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase
) -> None:
    out = make(tmp_path, PASSPHRASE)
    whole = out.read_bytes()
    header, block = crypto._HEADER.size, 1024 + 16
    assert (len(whole) - header) > 3 * block
    cuts = [0, 4, header - 1, *range(header, len(whole), block), len(whole) - 1]
    for cut in cuts + [c + 1 for c in cuts if c + 1 < len(whole)]:
        out.write_bytes(whole[:cut])
        with pytest.raises(BackupError):
            service.verify(out, passphrase=PASSPHRASE)


def test_truncated_plain_archive(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, None)
    whole = out.read_bytes()
    with tarfile.open(out) as tar:
        last = tar.getmembers()[-1]
    for cut in (0, 100, 700, len(whole) // 2, last.offset, last.offset_data + last.size - 1):
        out.write_bytes(whole[:cut])
        with pytest.raises(BackupError):
            service.verify(out, passphrase=None)


def test_single_byte_tamper(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, PASSPHRASE)
    whole = out.read_bytes()
    positions = [*range(0, crypto._HEADER.size), *range(crypto._HEADER.size, len(whole), 397)]
    for position in [*positions, len(whole) - 1]:
        damaged = bytearray(whole)
        damaged[position] ^= 0x01
        out.write_bytes(bytes(damaged))
        with pytest.raises(BackupError):
            service.verify(out, passphrase=PASSPHRASE)


def test_appended_bytes_are_detected(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = make(tmp_path, PASSPHRASE)
    out.write_bytes(out.read_bytes() + b"x" * 40)
    with pytest.raises(BackupError):
        service.verify(out, passphrase=PASSPHRASE)


@pytest.mark.parametrize("case", ["altered", "missing", "extra", "duplicate", "no_manifest"])
def test_manifest_mismatch(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, case: str
) -> None:
    out = make(tmp_path, None)
    items = members(out)
    if case == "altered":
        items[0] = (items[0][0], b"X" + items[0][1][1:])
    elif case == "missing":
        del items[1]
    elif case == "extra":
        items.insert(1, (tarfile.TarInfo("data/originals/zz"), b"planted"))
    elif case == "duplicate":
        items.insert(1, items[0])
    else:
        del items[-1]
    rebuild(out, items)
    with pytest.raises(BackupError):
        service.verify(out, passphrase=None)
    assert_refused(out, fake_db, data_dir, ".", force=True)


def _link(kind: bytes, name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = "/etc/passwd"
    return info


@pytest.mark.parametrize(
    "info",
    [
        tarfile.TarInfo("../evil"),
        tarfile.TarInfo("data/originals/../../evil"),
        tarfile.TarInfo("/etc/evil"),
        tarfile.TarInfo("C:/evil"),
        tarfile.TarInfo("data/originals/..\\..\\evil"),
        tarfile.TarInfo("data/models/evil"),
        tarfile.TarInfo(".env"),
        _link(tarfile.SYMTYPE, "data/originals/link"),
        _link(tarfile.LNKTYPE, "data/originals/hard"),
        _link(tarfile.CHRTYPE, "data/originals/device"),
        _link(tarfile.FIFOTYPE, "data/originals/fifo"),
        _link(tarfile.DIRTYPE, "data/originals/dir"),
    ],
    ids=lambda i: i.name,
)
def test_unsafe_entries_refused(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, info: tarfile.TarInfo
) -> None:
    out = make(tmp_path, None)
    rebuild(out, [(info, b""), *members(out)])
    assert_refused(out, fake_db, data_dir, "Refusing the archive", force=True)
    assert not list(tmp_path.rglob("evil"))


def test_overwrite_refused(tmp_path: Path, data_dir: Path, fake_db: FakeDatabase) -> None:
    out = tmp_path / "b.tar"
    out.write_bytes(b"precious")
    with pytest.raises(BackupError, match="already exists"):
        service.create(out, passphrase=None)
    assert out.read_bytes() == b"precious"
    service.create(out, passphrase=None, force=True)
    service.verify(out, passphrase=None)


def test_failed_backup_leaves_nothing(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(archive, "write", _fail)
    with pytest.raises(BackupError, match="No space"):
        service.create(tmp_path / "b.tar", passphrase=None)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data"]


def test_no_environment_value_in_the_archive(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-marker-not-real-1234567890")
    out = make(tmp_path, None)
    blob = out.read_bytes()
    manifest = next(body for info, body in members(out) if info.name == "manifest.json")
    secrets_ = [
        os.environ["MAGI_SECRET_KEY"],
        os.environ["ANTHROPIC_API_KEY"],
        os.environ["DATABASE_URL"],
    ]
    for value in secrets_:
        assert value.encode() not in blob and value not in manifest.decode()
    assert set(json.loads(manifest)) == {
        "format_version",
        "app_version",
        "alembic_head",
        "created_at",
        "database_dump",
        "files",
    }


def test_connection_goes_through_the_environment_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        get_settings(), "database_url", "postgresql://op:pa%40ss-word@db.test:6543/magi"
    )
    seen: list[tuple[list[str], dict[str, str]]] = []

    def _run(command: list[str], *, env: dict[str, str], **kwargs: object) -> Any:
        seen.append((command, env))
        return subprocess.CompletedProcess(command, 1, b"", b"auth failed for pa@ss-word")

    monkeypatch.setattr(subprocess, "run", _run)
    with pytest.raises(BackupError) as failure:
        database.dump("pg_dump", Path("x.dump"))
    with pytest.raises(BackupError):
        database.restore("pg_restore", Path("x.dump"), clean=True)
    assert "pa@ss-word" not in str(failure.value)
    for command, env in seen:
        line = " ".join(command)
        assert not any(part in line for part in ("pa@ss", "db.test", "6543", "op:"))
        assert (env["PGHOST"], env["PGPORT"], env["PGUSER"]) == ("db.test", "6543", "op")
        assert env["PGPASSWORD"] == "pa@ss-word" and env["PGDATABASE"] == "magi"
        assert "MAGI_SECRET_KEY" not in env and "DATABASE_URL" not in env
    assert {"--clean", "--if-exists", "--single-transaction"} <= set(seen[1][0])


def test_command_line(
    tmp_path: Path,
    data_dir: Path,
    fake_db: FakeDatabase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = tmp_path / "pass"
    secret.write_bytes(PASSPHRASE + b"\r\n")
    out = str(tmp_path / "b.enc")
    option = ["--passphrase-file", str(secret)]
    assert cli.main(["backup", out, *option]) == 0
    assert cli.main(["backup-verify", out, *option]) == 0
    assert cli.main(["backup", out, *option]) == 1
    assert cli.main(["restore", out, *option]) == 1  # originals present, no --force
    assert cli.main(["restore", out, *option, "--force"]) == 0
    assert cli.main(["backup-verify", out]) == 1
    captured = capsys.readouterr()
    assert "already exists" in captured.err and "alembic upgrade head" in captured.out
    assert fake_db.keep_pending is False
    closed = (
        "4 answer(s) under way, 2 approved change(s) not made, 3 approval(s) for a session, "
        "5 e-mail(s) not sent, 6 recovery link(s)"
    )
    assert "7 deleted user(s) due to be purged are kept 7 more days" in captured.out
    assert "Sharing, visibility and Nik operations" in captured.out
    assert closed in captured.out and "go on when MAGI starts" not in captured.out
    assert PASSPHRASE.decode() not in captured.out + captured.err


def test_pending_work_is_kept_only_when_asked(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    out = str(make(tmp_path, None))
    assert cli.main(["restore", out, "--force", "--keep-pending"]) == 0
    assert fake_db.keep_pending is True
    printed = capsys.readouterr().out
    assert "go on when MAGI starts" in printed and "Closed:" not in printed


def _fail_restore(*args: object, **kwargs: object) -> None:
    raise BackupError("pg_restore failed")


def assert_untouched(data_dir: Path, before: dict[str, bytes]) -> None:
    assert originals_of(data_dir) == before
    assert sorted(p.name for p in data_dir.iterdir()) == ["models", "originals"]


def test_failing_pg_restore_puts_the_files_back(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    (data_dir / "originals" / "extra").write_bytes(b"later upload")
    before = originals_of(data_dir)
    monkeypatch.setattr(database, "restore", _fail_restore)
    with pytest.raises(BackupError, match="nothing was changed") as failure:
        service.restore(out, passphrase=None, force=True)
    assert str(data_dir / "originals") in str(failure.value)
    assert_untouched(data_dir, before)


@pytest.mark.parametrize("step", ["away", "in"])
def test_failing_swap(
    tmp_path: Path,
    data_dir: Path,
    fake_db: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    out = make(tmp_path, None)
    before = originals_of(data_dir)
    rename = Path.rename

    def _rename(self: Path, target: Path) -> Path:
        away = step == "away" and self == data_dir / "originals"
        into = step == "in" and self.parent.name == "data" and self.name == "originals"
        if away or into:
            raise OSError(13, "Permission denied")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", _rename)
    with pytest.raises(BackupError, match="nothing was changed"):
        service.restore(out, passphrase=None, force=True)
    assert fake_db.restored is None
    assert_untouched(data_dir, before)


def test_files_that_cannot_be_put_back_are_named(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    rename = Path.rename

    def _rename(self: Path, target: Path) -> Path:
        if self.name.startswith(".originals-previous-"):
            raise OSError(13, "Permission denied")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", _rename)
    monkeypatch.setattr(database, "restore", _fail_restore)
    with pytest.raises(BackupError, match="could not be put back") as failure:
        service.restore(out, passphrase=None, force=True)
    previous = next(data_dir.glob(".originals-previous-*"))
    assert str(previous) in str(failure.value)
    assert (data_dir / guard.MARKER).exists()


def test_killed_restore_is_reported(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    seen: list[dict[str, Any]] = []

    def _look(*args: object, **kwargs: object) -> None:
        seen.append(json.loads((data_dir / guard.MARKER).read_text(encoding="utf-8")))

    monkeypatch.setattr(database, "restore", _look)
    service.restore(out, passphrase=None, force=True)
    assert seen[0]["step"] == "database" and not (data_dir / guard.MARKER).exists()

    # Killed there: its folders and its marker are left.
    left = [Path(seen[0][k]) for k in ("previous", "staging")]
    for folder in left:
        folder.mkdir()
        (folder / "file").write_bytes(b"x")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    state = {**seen[0], "left": [str(elsewhere)]}
    (data_dir / guard.MARKER).write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(BackupError, match="did not finish") as failure:
        service.restore(out, passphrase=None)
    assert seen[0]["previous"] in str(failure.value) and guard.AGAIN in str(failure.value)

    # Again, and it fails: MAGI still may not start.
    with monkeypatch.context() as patch:
        patch.setattr(database, "restore", _fail_restore)
        with pytest.raises(BackupError, match="nothing was changed"):
            service.restore(out, passphrase=None, force=True)
    assert json.loads((data_dir / guard.MARKER).read_text(encoding="utf-8")) == state
    assert all(folder.exists() for folder in left)

    # Again, to the end: nothing is left but what is not of a restore.
    service.restore(out, passphrase=None, force=True)
    assert_untouched(data_dir, FILES)
    guard.refuse_unfinished()
    assert elsewhere.exists()


def test_revocation_and_audit(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    assert [a for a, _ in fake_db.events] == ["backup.created"]
    done = service.restore(out, passphrase=None, force=True)
    assert done.revoked == {"login_sessions": 2, "api_keys": 1}
    action, details = fake_db.events[-1]
    assert action == "backup.restored"
    assert set(details) == {"archive_created_at", "archive_alembic_head", "archive_app_version"}

    def _fail(*args: object, **kwargs: object) -> None:
        raise BackupError("no connection")

    monkeypatch.setattr(database, "revoke_and_record", _fail)
    with pytest.raises(BackupError, match="could NOT be revoked") as failure:
        service.restore(out, passphrase=None, force=True)
    previous = str(next(data_dir.glob(".originals-previous-*")))
    assert previous in str(failure.value)
    # The data is there and nothing was closed: MAGI does not start.
    with pytest.raises(guard.RestoreUnfinished, match="not closed") as refused:
        guard.refuse_unfinished()
    assert previous in str(refused.value) and guard.AGAIN in str(refused.value)


def test_no_archive_without_its_audit_event(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*args: object) -> None:
        raise BackupError("audit refused")

    monkeypatch.setattr(database, "record_event", _fail)
    with pytest.raises(BackupError, match="audit refused"):
        service.create(tmp_path / "b.tar", passphrase=None)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data"]


def test_an_interrupted_command_leaves_the_guard(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)

    def _interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    for step in ("restore", "revoke_and_record"):
        with monkeypatch.context() as patch:
            patch.setattr(database, step, _interrupt)
            with pytest.raises(KeyboardInterrupt):
                service.restore(out, passphrase=None, force=True)
        with pytest.raises(guard.RestoreUnfinished):
            guard.refuse_unfinished()
    service.restore(out, passphrase=None, force=True)
    guard.refuse_unfinished()
    assert_untouched(data_dir, FILES)


def test_nothing_is_restored_without_a_marker(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    before = originals_of(data_dir)

    def _refused(*args: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(service, "_write_marker", _refused)
    with pytest.raises(BackupError, match="Permission denied"):
        service.restore(out, passphrase=None, force=True)
    assert fake_db.restored is None
    assert_untouched(data_dir, before)


def test_a_marker_that_cannot_be_read_counts(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    guard.refuse_unfinished()
    marker = data_dir / guard.MARKER
    for content in ("", "[]", "{}", "null"):
        marker.write_text(content, encoding="utf-8")
        with pytest.raises(guard.RestoreUnfinished, match="cannot be read"):
            guard.refuse_unfinished()
    marker.unlink()

    def _refused(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", _refused)
        with pytest.raises(guard.RestoreUnfinished, match="PermissionError"):
            guard.refuse_unfinished()
    # A directory that is not there holds no marker, but it is said.
    monkeypatch.setattr(guard.log, "disabled", False)  # the migrations of the tests do
    monkeypatch.setattr(get_settings(), "data_dir", data_dir / "missing")
    guard.refuse_unfinished()
    assert "does not exist" in caplog.text


@pytest.mark.parametrize("program", ["api", "migrations", "unlock", "eval"])
def test_nothing_starts_after_an_unfinished_restore(data_dir: Path, program: str) -> None:
    """The real processes, as Compose starts them; no database is needed to refuse."""
    marker = data_dir / guard.MARKER
    state = {"started": "now", "previous": None, "staging": "s", "step": "revoke"}
    marker.write_text(json.dumps(state), encoding="utf-8")
    command = {
        "api": ["uvicorn", "magi.main:app", "--host", "127.0.0.1", "--port", "0"],
        "migrations": ["alembic", "upgrade", "head"],
        "unlock": ["magi.cli", "unlock", "--username", "ann"],
        "eval": ["magi.cli", "eval", "export", str(data_dir / "cases.yaml")],
    }[program]
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", *command],
        cwd=Path(__file__).parents[1],
        env={
            **os.environ,
            "MAGI_DATA_DIR": str(data_dir),
            "DATABASE_URL": "postgresql://nobody:x@127.0.0.1:1/magi_test",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode not in (0, None)
    assert "MAGI does not start" in done.stderr and guard.AGAIN in done.stderr
    assert "Uvicorn running" not in done.stderr


def test_a_client_that_connects_during_the_load_stops_the_closing_step(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)

    def _look() -> None:
        if fake_db.restored is not None:
            raise BackupError("Other clients are connected")

    monkeypatch.setattr(database, "refuse_other_clients", _look)
    with pytest.raises(BackupError, match=r"Other clients.*does not start"):
        service.restore(out, passphrase=None, force=True)
    assert [a for a, _ in fake_db.events] == ["backup.created"]
    with pytest.raises(guard.RestoreUnfinished):
        guard.refuse_unfinished()


async def test_the_start_up_checks_before_anything_else(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (data_dir / guard.MARKER).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(main, "close_stale_streams", lambda: pytest.fail("the database was used"))
    with pytest.raises(guard.RestoreUnfinished):
        async with main.lifespan(main.app):
            pytest.fail("started")


class _FakeConnection:
    """Answers the column lookups for the tables it has; records every statement."""

    def __init__(self, tables: dict[str, set[str]]) -> None:
        self.tables = tables
        self.statements: list[str] = []

    async def execute(self, statement: object, parameters: dict[str, str] | None = None) -> Any:
        sql = str(statement)
        if "information_schema" in sql:
            columns = sorted(self.tables.get((parameters or {})["table"], set()))
            scalars = SimpleNamespace(all=lambda: columns)
            return SimpleNamespace(scalars=lambda: scalars)
        self.statements.append(sql)
        return SimpleNamespace(rowcount=3)


async def test_revocation_tolerates_an_older_schema() -> None:
    old = _FakeConnection({"login_sessions": {"revoked_at"}})
    assert await database.revoke_credentials(old) == {"login_sessions": 3}  # type: ignore[arg-type]
    assert not any("api_keys" in s for s in old.statements)
    new = _FakeConnection({"login_sessions": {"revoked_at"}, "api_keys": {"revoked_at"}})
    revoked = await database.revoke_credentials(new)  # type: ignore[arg-type]
    assert revoked == {"login_sessions": 3, "api_keys": 3}
    with pytest.raises(BackupError, match="audit log"):
        await database.insert_event(old, "backup.created", {})  # type: ignore[arg-type]


def test_created_files_are_private(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, None)
    target = tmp_path / "other"
    monkeypatch.setattr(get_settings(), "data_dir", target)
    service.restore(out, passphrase=None)
    assert originals_of(target) == FILES  # byte for byte, no newline translation
    if os.name == "posix":
        for path in (target / "originals").rglob("*"):
            assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)


def test_expensive_scrypt_header_is_refused_before_deriving(
    tmp_path: Path, data_dir: Path, fake_db: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = make(tmp_path, PASSPHRASE)
    whole = bytearray(out.read_bytes())
    whole[9], whole[10] = 20, 8  # 1 GiB
    out.write_bytes(bytes(whole))
    monkeypatch.setattr(crypto, "_key", lambda *args: pytest.fail("derived"))
    with pytest.raises(BackupError, match="invalid parameters"):
        service.verify(out, passphrase=PASSPHRASE)


def test_short_passphrase_refused(tmp_path: Path) -> None:
    path = tmp_path / "p"
    path.write_bytes(b"elevenchars\r\n")
    with pytest.raises(BackupError, match="at least 12"):
        crypto.read_passphrase(path)
    path.write_bytes(b"twelve chars\n")
    assert crypto.read_passphrase(path) == b"twelve chars"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_readable_passphrase_file_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "p"
    path.write_bytes(PASSPHRASE)
    path.chmod(0o644)
    crypto.read_passphrase(path)
    assert "warning" in capsys.readouterr().err


def test_client_errors_do_not_quote_rows() -> None:
    cleaned = database.clean_errors(
        "pg_restore: error: could not execute query: ERROR:  duplicate key\n"
        "DETAIL:  Key (username)=(marker-one) already exists.\n"
        "CONTEXT:  SQL statement\n"
        'pg_restore: error: COPY failed for table "users": ERROR:  bad input "marker-two"\n'
        "marker-three\n"
    )
    assert "duplicate key" in cleaned and 'COPY failed for table "users"' in cleaned
    assert "marker" not in cleaned
