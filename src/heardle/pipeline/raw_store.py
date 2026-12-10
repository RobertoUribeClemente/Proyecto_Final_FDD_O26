"""Persistence layer for complete decoded Apple API JSON responses."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import boto3
from botocore.exceptions import ClientError

DEFAULT_LOCAL_DIR = Path("data/raw")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MAX_S3_CONFLICT_RETRIES = 2


class RawStoreError(Exception):
    """Base error for RawStore failures."""


class DuplicateRawResponseError(RawStoreError, FileExistsError):
    """Raised when attempting to overwrite an existing raw response."""


class S3ClientProtocol(Protocol):
    """Minimal S3 client interface required by RawStore."""

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str,
        IfNoneMatch: str = "*",
    ) -> Any: ...


def _default_run_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{uuid4()}"


def _validate_segment(value: str, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    if (
        not value
        or value in {".", ".."}
        or ".." in value
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or not _SAFE_SEGMENT_RE.fullmatch(value)
    ):
        raise ValueError(
            f"Invalid {field_name} {value!r}: must be a single safe path segment"
        )
    return value


class RawStore:
    """Persist complete decoded Apple API responses to local disk or AWS S3.

    Responses are immutable once written for a given ``(run_date, run_id, name)``.
    Attempting to save a duplicate raises ``DuplicateRawResponseError``.
    """

    def __init__(
        self,
        local_dir: Path | str = DEFAULT_LOCAL_DIR,
        s3_bucket: str | None = None,
        s3_client: S3ClientProtocol | None = None,
        run_id: str | None = None,
    ) -> None:
        """Configure local or S3 raw storage for a single ingestion run."""
        self.local_dir: Path = Path(local_dir)

        raw_bucket = os.environ.get("S3_BUCKET", "") if s3_bucket is None else s3_bucket
        if not isinstance(raw_bucket, str):
            raise TypeError("s3_bucket must be a string or None")
        self.s3_bucket: str = raw_bucket.strip()
        if self.s3_bucket and (
            "/" in self.s3_bucket
            or "\\" in self.s3_bucket
            or ".." in self.s3_bucket
            or "\x00" in self.s3_bucket
            or any(ch.isspace() for ch in self.s3_bucket)
        ):
            raise ValueError(f"Invalid s3_bucket {self.s3_bucket!r}")

        self._s3_client: S3ClientProtocol | None = s3_client
        self.run_id: str = (
            _default_run_id()
            if run_id is None
            else _validate_segment(run_id, field_name="run_id")
        )

    def save(self, name: str, payload: dict[str, Any], run_date: date) -> str:
        """Persist a decoded JSON payload and return its local path or S3 URI.

        Raises ``DuplicateRawResponseError`` if a response for the same
        ``(run_date, run_id, name)`` already exists.
        """
        safe_name = _validate_segment(name, field_name="name")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dict")
        if not isinstance(run_date, date):
            raise TypeError("run_date must be a date")

        date_str = run_date.strftime("%Y-%m-%d")
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)

        if self.s3_bucket:
            return self._save_s3(
                date_str=date_str,
                name=safe_name,
                serialized=serialized,
            )
        return self._save_local(
            date_str=date_str,
            name=safe_name,
            serialized=serialized,
        )

    def _get_s3_client(self) -> S3ClientProtocol:
        if self._s3_client is None:
            self._s3_client = boto3.client("s3")
        return self._s3_client

    def _save_local(self, *, date_str: str, name: str, serialized: str) -> str:
        date_dir = self.local_dir / date_str
        run_dir = date_dir / self.run_id
        relative_target = run_dir / f"{name}.json"

        for component in (self.local_dir, date_dir, run_dir, relative_target):
            if component.is_symlink():
                raise ValueError(f"Refusing to follow symlink at {component}")

        base_dir = self.local_dir.resolve()
        resolved_target = relative_target.resolve()
        if not resolved_target.is_relative_to(base_dir):
            raise ValueError(
                f"Resolved path {resolved_target} escapes local_dir {base_dir}"
            )

        run_dir.mkdir(parents=True, exist_ok=True)
        for component in (self.local_dir, date_dir, run_dir, relative_target):
            if component.is_symlink():
                raise ValueError(f"Refusing to follow symlink at {component}")

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=run_dir,
                prefix=f".{name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            try:
                os.link(tmp_path, resolved_target)
            except FileExistsError as exc:
                raise DuplicateRawResponseError(
                    f"Raw response already exists at {relative_target}"
                ) from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)

        return str(relative_target)

    def _save_s3(self, *, date_str: str, name: str, serialized: str) -> str:
        key = f"raw/{date_str}/{self.run_id}/{name}.json"
        client = self._get_s3_client()
        body = serialized.encode("utf-8")

        for attempt in range(_MAX_S3_CONFLICT_RETRIES + 1):
            try:
                client.put_object(
                    Bucket=self.s3_bucket,
                    Key=key,
                    Body=body,
                    ContentType="application/json",
                    IfNoneMatch="*",
                )
                return f"s3://{self.s3_bucket}/{key}"
            except ClientError as exc:
                error_code = exc.response.get("Error", {}).get("Code")
                http_status = exc.response.get("ResponseMetadata", {}).get(
                    "HTTPStatusCode"
                )
                if error_code == "PreconditionFailed" or http_status == 412:
                    raise DuplicateRawResponseError(
                        f"Raw response already exists at s3://{self.s3_bucket}/{key}"
                    ) from exc
                if (
                    error_code == "ConditionalRequestConflict"
                    and attempt < _MAX_S3_CONFLICT_RETRIES
                ):
                    continue
                raise

        raise AssertionError("unreachable")
