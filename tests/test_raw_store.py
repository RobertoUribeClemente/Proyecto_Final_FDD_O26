"""Unit tests for RawStore local and S3 persistence."""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from heardle.pipeline.raw_store import DuplicateRawResponseError, RawStore

RUN_DATE = date(2026, 12, 10)


def _make_stubbed_s3_client() -> tuple[Any, Stubber]:
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    stubber = Stubber(client)
    return client, stubber


def test_local_save_creates_directories_and_roundtrips_unicode_nested_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("S3_BUCKET", "")
    store = RawStore(local_dir=tmp_path / "raw", run_id="run-001")

    payload: dict[str, Any] = {
        "resultCount": 1,
        "results": [
            {
                "trackId": 1570323056,
                "trackName": "Tití Me Preguntó",
                "artistName": "Bad Bunny & Café Tacvba — 日本語",
                "metadata": {
                    "nested": [1, 2.5, True, False, None],
                    "extraField": "keep-me-unchanged",
                },
            }
        ],
    }

    returned = store.save("lookup_1570323056", payload, RUN_DATE)
    expected_path = (
        tmp_path / "raw" / "2026-12-10" / "run-001" / "lookup_1570323056.json"
    )

    assert returned == str(expected_path)
    assert expected_path.is_file()

    raw_text = expected_path.read_text(encoding="utf-8")
    assert "Tití Me Preguntó" in raw_text
    assert "日本語" in raw_text
    assert json.loads(raw_text) == payload
    assert list(expected_path.parent.iterdir()) == [expected_path]


def test_local_default_dir_uses_data_raw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    store = RawStore(run_id="run-default")

    returned = store.save("chart", {"feed": {"results": []}}, RUN_DATE)

    assert returned == "data/raw/2026-12-10/run-default/chart.json"
    assert (tmp_path / returned).is_file()


def test_explicit_empty_s3_bucket_overrides_env_for_local_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("S3_BUCKET", "env-bucket-should-not-be-used")
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-local")

    returned = store.save("chart", {"ok": True}, RUN_DATE)

    assert returned == str(tmp_path / "2026-12-10" / "run-local" / "chart.json")
    assert Path(returned).is_file()


@pytest.mark.parametrize(
    "payload",
    [
        {"resultCount": 0, "results": []},
        {},
    ],
)
def test_supports_empty_lookup_responses_locally_and_on_s3_with_exact_payload(
    tmp_path: Path,
    payload: dict[str, Any],
) -> None:
    local_store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-empty")
    local_path = Path(local_store.save("lookup_999", payload, RUN_DATE))
    assert json.loads(local_path.read_text(encoding="utf-8")) == payload

    s3_client, stubber = _make_stubbed_s3_client()
    expected_body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    stubber.add_response(
        "put_object",
        {"ETag": '"etag-empty"'},
        {
            "Bucket": "heardle-raw",
            "Key": "raw/2026-12-10/run-empty/lookup_999.json",
            "Body": expected_body,
            "ContentType": "application/json",
            "IfNoneMatch": "*",
        },
    )
    with stubber:
        s3_store = RawStore(
            s3_bucket="heardle-raw",
            s3_client=s3_client,
            run_id="run-empty",
        )
        uri = s3_store.save("lookup_999", payload, RUN_DATE)

    assert uri == "s3://heardle-raw/raw/2026-12-10/run-empty/lookup_999.json"


def test_s3_save_with_botocore_stubber_preserves_json_and_conditional_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("S3_BUCKET", "heardle-raw-bucket")
    s3_client, stubber = _make_stubbed_s3_client()

    payload: dict[str, Any] = {
        "feed": {
            "title": "Top Songs — México",
            "results": [{"id": "1570323056", "name": "Yonaguni"}],
        }
    }
    captured: dict[str, Any] = {}

    class CapturingS3Client:
        def put_object(
            self,
            *,
            Bucket: str,
            Key: str,
            Body: bytes,
            ContentType: str,
            IfNoneMatch: str = "*",
        ) -> dict[str, str]:
            captured["Bucket"] = Bucket
            captured["Key"] = Key
            captured["Body"] = Body
            captured["ContentType"] = ContentType
            captured["IfNoneMatch"] = IfNoneMatch
            return s3_client.put_object(
                Bucket=Bucket,
                Key=Key,
                Body=Body,
                ContentType=ContentType,
                IfNoneMatch=IfNoneMatch,
            )

    stubber.add_response(
        "put_object",
        {"ETag": '"abc123"'},
        {
            "Bucket": "heardle-raw-bucket",
            "Key": "raw/2026-12-10/run-s3/chart.json",
            "Body": ANY,
            "ContentType": "application/json",
            "IfNoneMatch": "*",
        },
    )

    with stubber:
        store = RawStore(
            local_dir=tmp_path,
            s3_client=CapturingS3Client(),
            run_id="run-s3",
        )
        uri = store.save("chart", payload, RUN_DATE)

    assert uri == "s3://heardle-raw-bucket/raw/2026-12-10/run-s3/chart.json"
    assert captured["Bucket"] == "heardle-raw-bucket"
    assert captured["Key"] == "raw/2026-12-10/run-s3/chart.json"
    assert captured["ContentType"] == "application/json"
    assert captured["IfNoneMatch"] == "*"
    assert isinstance(captured["Body"], bytes)
    decoded_text = captured["Body"].decode("utf-8")
    assert "Top Songs — México" in decoded_text
    assert json.loads(decoded_text) == payload
    assert list(tmp_path.iterdir()) == []


def test_duplicate_local_save_raises_and_preserves_original_response(
    tmp_path: Path,
) -> None:
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-dup")
    original_payload = {"trackId": 1, "trackName": "Original"}
    duplicate_payload = {"trackId": 1, "trackName": "Overwritten"}

    saved_path = Path(store.save("lookup_1", original_payload, RUN_DATE))

    with pytest.raises(DuplicateRawResponseError):
        store.save("lookup_1", duplicate_payload, RUN_DATE)

    assert json.loads(saved_path.read_text(encoding="utf-8")) == original_payload
    assert list(saved_path.parent.iterdir()) == [saved_path]


def test_s3_duplicate_conditional_write_raises_without_fallback(
    tmp_path: Path,
) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    stubber.add_client_error(
        "put_object",
        service_error_code="PreconditionFailed",
        service_message="At least one pre-condition failed",
        http_status_code=412,
    )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=s3_client,
        run_id="run-s3-dup",
    )

    with stubber:
        with pytest.raises(DuplicateRawResponseError):
            store.save("chart", {"a": 1}, RUN_DATE)

    assert list(tmp_path.iterdir()) == []


def test_s3_conditional_request_conflict_retries_and_succeeds_preserving_if_none_match(
    tmp_path: Path,
) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    attempts: list[str | None] = []

    class RecordingS3Client:
        def put_object(
            self,
            *,
            Bucket: str,
            Key: str,
            Body: bytes,
            ContentType: str,
            IfNoneMatch: str = "*",
        ) -> Any:
            attempts.append(IfNoneMatch)
            return s3_client.put_object(
                Bucket=Bucket,
                Key=Key,
                Body=Body,
                ContentType=ContentType,
                IfNoneMatch=IfNoneMatch,
            )

    stubber.add_client_error(
        "put_object",
        service_error_code="ConditionalRequestConflict",
        service_message="A conflicting conditional operation is currently in progress",
        http_status_code=409,
    )
    stubber.add_client_error(
        "put_object",
        service_error_code="ConditionalRequestConflict",
        service_message="A conflicting conditional operation is currently in progress",
        http_status_code=409,
    )
    stubber.add_response(
        "put_object",
        {"ETag": '"ok-after-retry"'},
        {
            "Bucket": "heardle-raw",
            "Key": "raw/2026-12-10/run-s3-retry/chart.json",
            "Body": ANY,
            "ContentType": "application/json",
            "IfNoneMatch": "*",
        },
    )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=RecordingS3Client(),
        run_id="run-s3-retry",
    )

    with stubber:
        uri = store.save("chart", {"ok": True}, RUN_DATE)

    assert uri == "s3://heardle-raw/raw/2026-12-10/run-s3-retry/chart.json"
    assert attempts == ["*", "*", "*"]
    assert list(tmp_path.iterdir()) == []


def test_s3_conditional_request_conflict_exhausted_retries_propagates_client_error(
    tmp_path: Path,
) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    calls = 0

    class CountingS3Client:
        def put_object(
            self,
            *,
            Bucket: str,
            Key: str,
            Body: bytes,
            ContentType: str,
            IfNoneMatch: str = "*",
        ) -> Any:
            nonlocal calls
            calls += 1
            return s3_client.put_object(
                Bucket=Bucket,
                Key=Key,
                Body=Body,
                ContentType=ContentType,
                IfNoneMatch=IfNoneMatch,
            )

    for _ in range(3):
        stubber.add_client_error(
            "put_object",
            service_error_code="ConditionalRequestConflict",
            service_message="Conflict",
            http_status_code=409,
        )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=CountingS3Client(),
        run_id="run-s3-exhausted",
    )

    with stubber:
        with pytest.raises(ClientError) as exc_info:
            store.save("chart", {"a": 1}, RUN_DATE)

    assert calls == 3
    assert exc_info.value.response["Error"]["Code"] == "ConditionalRequestConflict"
    assert list(tmp_path.iterdir()) == []


def test_s3_unrelated_409_error_propagates_without_retry_or_fallback(
    tmp_path: Path,
) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    calls = 0

    class CountingS3Client:
        def put_object(
            self,
            *,
            Bucket: str,
            Key: str,
            Body: bytes,
            ContentType: str,
            IfNoneMatch: str = "*",
        ) -> Any:
            nonlocal calls
            calls += 1
            return s3_client.put_object(
                Bucket=Bucket,
                Key=Key,
                Body=Body,
                ContentType=ContentType,
                IfNoneMatch=IfNoneMatch,
            )

    stubber.add_client_error(
        "put_object",
        service_error_code="OperationAborted",
        service_message="A conflicting conditional operation is currently in progress",
        http_status_code=409,
    )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=CountingS3Client(),
        run_id="run-s3-op-aborted",
    )

    with stubber:
        with pytest.raises(ClientError) as exc_info:
            store.save("chart", {"a": 1}, RUN_DATE)

    assert calls == 1
    assert not isinstance(exc_info.value, DuplicateRawResponseError)
    assert exc_info.value.response["Error"]["Code"] == "OperationAborted"
    assert list(tmp_path.iterdir()) == []


def test_s3_conflict_retry_resulting_in_412_raises_duplicate(tmp_path: Path) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    stubber.add_client_error(
        "put_object",
        service_error_code="ConditionalRequestConflict",
        service_message="Conflict",
        http_status_code=409,
    )
    stubber.add_client_error(
        "put_object",
        service_error_code="PreconditionFailed",
        service_message="At least one pre-condition failed",
        http_status_code=412,
    )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=s3_client,
        run_id="run-s3-conflict-412",
    )

    with stubber:
        with pytest.raises(DuplicateRawResponseError):
            store.save("chart", {"a": 1}, RUN_DATE)

    assert list(tmp_path.iterdir()) == []


def test_concurrent_local_saves_allow_only_one_winner(tmp_path: Path) -> None:
    workers = 6
    barrier = threading.Barrier(workers)
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-concurrent")

    def attempt(idx: int) -> str:
        barrier.wait()
        return store.save("chart", {"worker": idx}, RUN_DATE)

    successes: list[str] = []
    duplicates: list[DuplicateRawResponseError] = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt, idx) for idx in range(workers)]
        for fut in futures:
            try:
                successes.append(fut.result())
            except DuplicateRawResponseError as exc:
                duplicates.append(exc)

    assert len(successes) == 1
    assert len(duplicates) == workers - 1

    saved_path = Path(successes[0])
    saved_data = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved_data["worker"] in range(workers)
    assert list(saved_path.parent.iterdir()) == [saved_path]


def test_generated_run_id_retains_full_uuid_and_isolates_runs(
    tmp_path: Path,
) -> None:
    store_one = RawStore(local_dir=tmp_path, s3_bucket="")
    store_two = RawStore(local_dir=tmp_path, s3_bucket="")

    assert store_one.run_id != store_two.run_id

    for run_id in (store_one.run_id, store_two.run_id):
        _, uuid_part = run_id.split("-", maxsplit=1)
        parsed = uuid.UUID(uuid_part)
        assert parsed.version == 4
        assert str(parsed) == uuid_part

    path_one = Path(store_one.save("chart", {"run": 1}, RUN_DATE))
    path_two = Path(store_two.save("chart", {"run": 2}, RUN_DATE))

    assert path_one != path_two
    assert json.loads(path_one.read_text(encoding="utf-8")) == {"run": 1}
    assert json.loads(path_two.read_text(encoding="utf-8")) == {"run": 2}


def test_rejects_symlinks_in_date_run_and_destination_paths(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    # 1. Symlink at date directory
    base_date = tmp_path / "base_date"
    base_date.mkdir()
    (base_date / "2026-12-10").symlink_to(outside_dir)
    store_date = RawStore(local_dir=base_date, s3_bucket="", run_id="run-1")
    with pytest.raises(ValueError, match="symlink"):
        store_date.save("chart", {"a": 1}, RUN_DATE)

    # 2. Symlink at run directory
    base_run = tmp_path / "base_run"
    (base_run / "2026-12-10").mkdir(parents=True)
    (base_run / "2026-12-10" / "run-1").symlink_to(outside_dir)
    store_run = RawStore(local_dir=base_run, s3_bucket="", run_id="run-1")
    with pytest.raises(ValueError, match="symlink"):
        store_run.save("chart", {"a": 1}, RUN_DATE)

    # 3. Symlink at destination file
    base_dest = tmp_path / "base_dest"
    dest_run_dir = base_dest / "2026-12-10" / "run-1"
    dest_run_dir.mkdir(parents=True)
    outside_file = outside_dir / "target.json"
    (dest_run_dir / "chart.json").symlink_to(outside_file)
    store_dest = RawStore(local_dir=base_dest, s3_bucket="", run_id="run-1")
    with pytest.raises(ValueError, match="symlink"):
        store_dest.save("chart", {"a": 1}, RUN_DATE)
    assert not outside_file.exists()


@pytest.mark.parametrize(
    "bad_segment",
    [
        "",
        "   ",
        ".",
        "..",
        "../secret",
        "a/b",
        "a\\b",
        "foo..bar",
        ".hidden",
        "bad\x00name",
        "has space",
    ],
)
def test_rejects_path_traversal_in_name_and_run_id(
    tmp_path: Path,
    bad_segment: str,
) -> None:
    with pytest.raises(ValueError):
        RawStore(local_dir=tmp_path, s3_bucket="", run_id=bad_segment)

    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="valid-run")
    with pytest.raises(ValueError):
        store.save(bad_segment, {"a": 1}, RUN_DATE)


@pytest.mark.parametrize(
    "bad_bucket",
    ["bucket/prefix", "bucket\\key", "bad bucket", "a..b"],
)
def test_rejects_invalid_s3_bucket(bad_bucket: str) -> None:
    with pytest.raises(ValueError):
        RawStore(s3_bucket=bad_bucket)


def test_s3_error_propagates_without_falling_back_to_local(tmp_path: Path) -> None:
    s3_client, stubber = _make_stubbed_s3_client()
    stubber.add_client_error(
        "put_object",
        service_error_code="AccessDenied",
        service_message="Access Denied",
        http_status_code=403,
    )

    store = RawStore(
        local_dir=tmp_path,
        s3_bucket="heardle-raw",
        s3_client=s3_client,
        run_id="run-err",
    )

    with stubber:
        with pytest.raises(ClientError):
            store.save("chart", {"a": 1}, RUN_DATE)

    assert list(tmp_path.iterdir()) == []


def test_fsync_failure_cleans_up_temp_file_and_propagates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-fsync-fail")

    def failing_fsync(fd: int) -> None:
        raise OSError("fsync failed")

    monkeypatch.setattr("heardle.pipeline.raw_store.os.fsync", failing_fsync)

    with pytest.raises(OSError, match="fsync failed"):
        store.save("chart", {"a": 1}, RUN_DATE)

    run_dir = tmp_path / "2026-12-10" / "run-fsync-fail"
    assert list(run_dir.iterdir()) == []


def test_partial_write_failure_cleans_up_temp_file_and_propagates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-write-fail")
    real_named_tmp = __import__("tempfile").NamedTemporaryFile

    class PartialWriteFile:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.name = inner.name

        def write(self, data: str) -> int:
            self._inner.write(data[:5])
            raise OSError("partial write failed")

        def __enter__(self) -> PartialWriteFile:
            self._inner.__enter__()
            return self

        def __exit__(self, *args: Any) -> Any:
            return self._inner.__exit__(*args)

    def fake_named_temp_file(*args: Any, **kwargs: Any) -> PartialWriteFile:
        return PartialWriteFile(real_named_tmp(*args, **kwargs))

    monkeypatch.setattr(
        "heardle.pipeline.raw_store.tempfile.NamedTemporaryFile",
        fake_named_temp_file,
    )

    with pytest.raises(OSError, match="partial write failed"):
        store.save("chart", {"a": 1}, RUN_DATE)

    run_dir = tmp_path / "2026-12-10" / "run-write-fail"
    assert list(run_dir.iterdir()) == []


def test_cleanup_failure_preserves_primary_storage_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = RawStore(local_dir=tmp_path, s3_bucket="", run_id="run-cleanup-fail")

    def failing_fsync(fd: int) -> None:
        raise OSError("primary fsync error")

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("secondary cleanup error")

    monkeypatch.setattr("heardle.pipeline.raw_store.os.fsync", failing_fsync)
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    with pytest.raises(OSError, match="primary fsync error"):
        store.save("chart", {"a": 1}, RUN_DATE)
