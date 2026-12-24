from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse
from xml.etree import ElementTree

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError, ParamValidationError
from botocore.regions import EndpointResolverBuiltins

from apps.storage.s3_compat import (
    is_s3_batch_delete_compatibility_error,
    register_s3_delete_objects_compatibility,
)
from apps.storage.services.internal.s3_url_style import boto3_s3_addressing_style


DEFAULT_S3_ENDPOINT = "https://s3.amazonaws.com"
S3_OWNERSHIP_MARKER_PATH = ".hyperfilelens/repository-owner-v1.json"
BUCKET_REGION_LOOKUP_WORKERS = 10
BUCKET_REGION_LOOKUP_TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BucketSummary:
    name: str
    region_id: str | None = None


# Keep SDK/API capabilities in backend code. Provider Catalog remains focused
# on user-managed endpoint and Region data.
_PROVIDER_BUCKET_CAPABILITIES = {
    "aws": {"regional_list_buckets": True},
}
_ATOMIC_CREATE_IF_NONE_MATCH = "if_none_match"
_ATOMIC_CREATE_ALIYUN_FORBID_OVERWRITE = "aliyun_forbid_overwrite"
_ATOMIC_CREATE_HUAWEI_FORBID_OVERWRITE = "huawei_forbid_overwrite"
_PROVIDER_ATOMIC_CREATE_STRATEGIES = {
    "aliyun": _ATOMIC_CREATE_ALIYUN_FORBID_OVERWRITE,
    "huaweicloud": _ATOMIC_CREATE_HUAWEI_FORBID_OVERWRITE,
}
_BUCKET_REGION_FIELDS = (
    "BucketRegion",
    "LocationConstraint",
    "Location",
    "Region",
    "region",
    "location",
)
_REGIONAL_LIST_UNSUPPORTED_CODES = {
    "NotImplemented",
    "UnsupportedArgument",
    "UnsupportedOperation",
}


class S3ClientError(Exception):
    pass


def endpoint_for_requests(endpoint: str | None, *, use_tls: bool = True) -> str:
    raw = (endpoint or DEFAULT_S3_ENDPOINT).strip()
    if not raw:
        raw = DEFAULT_S3_ENDPOINT
    if "://" not in raw:
        raw = f"{'https' if use_tls else 'http'}://{raw}"
    parsed = urlparse(raw)
    scheme = parsed.scheme or ("https" if use_tls else "http")
    netloc = parsed.netloc or parsed.path
    path = parsed.path if parsed.netloc else ""
    return urlunparse((scheme, netloc.rstrip("/"), path.rstrip("/"), "", "", ""))


def endpoint_for_kopia(endpoint: str | None) -> str:
    raw = (endpoint or DEFAULT_S3_ENDPOINT).strip()
    if "://" in raw:
        parsed = urlparse(raw)
        return parsed.netloc or parsed.path.strip("/")
    return raw.strip("/")


def list_s3_buckets(
    *,
    endpoint: str | None,
    region: str | None,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> list[str]:
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        response = client.list_buckets()
    except (BotoCoreError, ClientError, TypeError) as exc:
        raise S3ClientError(_error_message("Unable to list S3 buckets", exc)) from exc
    return [
        str(bucket.get("Name") or "")
        for bucket in response.get("Buckets", [])
        if bucket.get("Name")
    ]


def list_s3_buckets_by_region(
    *,
    platform: str,
    endpoint: str | None,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = BUCKET_REGION_LOOKUP_TIMEOUT_SECONDS,
) -> list[str]:
    """List buckets confirmed to belong to ``region``.

    Providers with an explicitly declared native Region filter use that first.
    Other providers are filtered from ordinary ListBuckets metadata, with
    GetBucketLocation used only for buckets whose ListBuckets item has no
    Region metadata.
    """
    normalized_platform = str(platform or "").strip().lower()
    normalized_region = str(region or "").strip()
    if not normalized_region:
        raise S3ClientError("Region is required to list S3 buckets by Region.")

    client = _client(
        endpoint=endpoint,
        region=normalized_region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    _register_list_buckets_region_parser(client)
    if normalized_platform == "huaweicloud":
        _register_huawei_bucket_location_compatibility(client)
    capabilities = _PROVIDER_BUCKET_CAPABILITIES.get(normalized_platform, {})
    if capabilities.get("regional_list_buckets"):
        try:
            summaries = _list_bucket_summaries(
                client,
                request_args={"BucketRegion": normalized_region, "MaxBuckets": 1000},
            )
        except ParamValidationError as exc:
            if "BucketRegion" not in str(exc):
                raise S3ClientError(
                    _error_message("Unable to list S3 buckets by Region", exc)
                ) from exc
        except ClientError as exc:
            if _client_error_code(exc) not in _REGIONAL_LIST_UNSUPPORTED_CODES:
                raise S3ClientError(
                    _error_message("Unable to list S3 buckets by Region", exc)
                ) from exc
        except BotoCoreError as exc:
            raise S3ClientError(
                _error_message("Unable to list S3 buckets by Region", exc)
            ) from exc
        else:
            return _sorted_bucket_names(
                summary
                for summary in summaries
                if not summary.region_id
                or _bucket_region_matches(
                    platform=normalized_platform,
                    expected=normalized_region,
                    actual=summary.region_id,
                )
            )

    try:
        summaries = _list_bucket_summaries(client)
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(_error_message("Unable to list S3 buckets", exc)) from exc

    matched = [
        summary
        for summary in summaries
        if summary.region_id
        and _bucket_region_matches(
            platform=normalized_platform,
            expected=normalized_region,
            actual=summary.region_id,
        )
    ]
    unresolved = [summary for summary in summaries if not summary.region_id]
    if unresolved:
        matched.extend(
            _resolve_matching_bucket_regions(
                client=client,
                platform=normalized_platform,
                expected_region=normalized_region,
                buckets=unresolved,
            )
        )
    return _sorted_bucket_names(matched)


def ensure_s3_bucket(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> None:
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        response = client.list_buckets()
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(_error_message("Unable to list S3 buckets", exc)) from exc

    existing_names = {
        str(bucket_info.get("Name") or "")
        for bucket_info in response.get("Buckets", [])
        if bucket_info.get("Name")
    }
    if bucket in existing_names:
        return

    try:
        create_args = {"Bucket": bucket}
        create_bucket_configuration = _create_bucket_configuration(region)
        if create_bucket_configuration:
            create_args["CreateBucketConfiguration"] = create_bucket_configuration
        client.create_bucket(**create_args)
    except ClientError as exc:
        if _client_error_code(exc) in {
            "BucketAlreadyOwnedByYou",
            "BucketAlreadyExists",
        }:
            return
        raise S3ClientError(
            _error_message(f"Unable to create S3 bucket {bucket}", exc)
        ) from exc
    except BotoCoreError as exc:
        raise S3ClientError(
            _error_message(f"Unable to create S3 bucket {bucket}", exc)
        ) from exc


def create_s3_bucket(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
    allow_existing_owned: bool = False,
) -> bool:
    """Create a bucket and report whether this call created it."""
    if not str(bucket or "").strip():
        raise S3ClientError("Bucket name is required.")
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        create_args = {"Bucket": bucket}
        create_bucket_configuration = _create_bucket_configuration(region)
        if create_bucket_configuration:
            create_args["CreateBucketConfiguration"] = create_bucket_configuration
        client.create_bucket(**create_args)
    except ClientError as exc:
        if _client_error_code(exc) == "BucketAlreadyOwnedByYou":
            if allow_existing_owned:
                return False
            raise S3ClientError(
                f"Unable to create S3 bucket {bucket}: bucket already exists."
            ) from exc
        if _client_error_code(exc) in {
            "BucketAlreadyExists",
            "OperationAborted",
        }:
            raise S3ClientError(
                f"Unable to create S3 bucket {bucket}: bucket already exists."
            ) from exc
        if "CreateBucketConfiguration" in create_args and _client_error_code(exc) in {
            "InvalidLocationConstraint",
            "XMinioInvalidRequest",
        }:
            # Legacy single-Region gateways (e.g. older MinIO) reject the
            # LocationConstraint block; retry with the default placement.
            create_args.pop("CreateBucketConfiguration")
            try:
                client.create_bucket(**create_args)
            except ClientError as retry_exc:
                if (
                    allow_existing_owned
                    and _client_error_code(retry_exc) == "BucketAlreadyOwnedByYou"
                ):
                    return False
                raise S3ClientError(
                    _error_message(f"Unable to create S3 bucket {bucket}", retry_exc)
                ) from retry_exc
            except BotoCoreError as retry_exc:
                raise S3ClientError(
                    _error_message(f"Unable to create S3 bucket {bucket}", retry_exc)
                ) from retry_exc
            return True
        raise S3ClientError(
            _error_message(f"Unable to create S3 bucket {bucket}", exc)
        ) from exc
    except BotoCoreError as exc:
        raise S3ClientError(
            _error_message(f"Unable to create S3 bucket {bucket}", exc)
        ) from exc
    return True


def check_s3_bucket_readable(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> None:
    """Check an existing S3 bucket without creating or modifying objects."""
    if not str(bucket or "").strip():
        raise S3ClientError("Bucket name is required.")
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        client.head_bucket(Bucket=bucket)
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message(f"Unable to access bucket {bucket}", exc)
        ) from exc


def identify_s3_namespace(
    *,
    endpoint: str | None,
    region: str | None,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> str | None:
    """Return the provider account/owner identity when S3 exposes it."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        response = client.list_buckets()
    except (BotoCoreError, ClientError, TypeError):
        # Bucket-scoped credentials commonly deny ListBuckets. Callers must
        # then use the conservative endpoint namespace and storage marker.
        return None
    owner = response.get("Owner") if isinstance(response, dict) else None
    if not isinstance(owner, dict):
        return None
    return str(owner.get("ID") or owner.get("Id") or "").strip() or None


def read_s3_object(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    key: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
    max_bytes: int | None = None,
) -> bytes | None:
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        response = client.get_object(Bucket=bucket, Key=key)
        body = response.get("Body")
        if body is None:
            return b""
        try:
            if max_bytes is None:
                return body.read()
            content_length = response.get("ContentLength")
            if content_length is not None:
                content_length = int(content_length)
            if content_length is not None and content_length > max_bytes:
                raise S3ClientError("Repository metadata exceeds the size limit.")
            from .repository_health_budget import remaining_health_seconds

            chunks = []
            size = 0
            while size <= max_bytes:
                if content_length is not None and size == content_length:
                    break
                remaining = remaining_health_seconds(timeout_seconds)
                set_timeout = getattr(body, "set_socket_timeout", None)
                if callable(set_timeout):
                    try:
                        set_timeout(remaining)
                    except AttributeError:
                        # urllib3 releases the socket at EOF (including unknown
                        # length responses). Timeout adjustment is best effort;
                        # the client timeout and shared deadline still apply.
                        pass
                chunk = body.read(min(16384, max_bytes + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            data = b"".join(chunks)
            if len(data) > max_bytes:
                raise S3ClientError("Repository metadata exceeds the size limit.")
            return data
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
    except ClientError as exc:
        if _client_error_code(exc) in {"NoSuchKey", "NotFound", "404"}:
            return None
        raise S3ClientError(
            _error_message("Unable to read repository ownership marker", exc)
        ) from exc
    except BotoCoreError as exc:
        raise S3ClientError(
            _error_message("Unable to read repository ownership marker", exc)
        ) from exc


def delete_s3_object(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    key: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> None:
    """Delete one exact object after the ownership service authorizes it."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        client.delete_object(Bucket=bucket, Key=key)
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message("Unable to remove legacy repository ownership marker", exc)
        ) from exc


def put_s3_object_if_absent(
    *,
    platform: str | None = None,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    key: str,
    body: bytes,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> bool:
    """Create an ownership marker without replacing a known existing object."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    put_args = {
        "Bucket": bucket,
        "Key": key,
        "Body": body,
        "ContentLength": len(body),
        "ContentType": "application/json",
    }
    atomic_create_strategy = _s3_atomic_create_strategy(
        platform=platform,
        endpoint=endpoint,
    )
    if atomic_create_strategy == _ATOMIC_CREATE_ALIYUN_FORBID_OVERWRITE:
        client.meta.events.register_first(
            "before-sign.s3.PutObject",
            _add_aliyun_forbid_overwrite_header,
            unique_id="hfl-aliyun-forbid-overwrite",
        )
    elif atomic_create_strategy == _ATOMIC_CREATE_HUAWEI_FORBID_OVERWRITE:
        client.meta.events.register_first(
            "before-sign.s3.PutObject",
            _add_huawei_forbid_overwrite_header,
            unique_id="hfl-huawei-forbid-overwrite",
        )
    else:
        put_args["IfNoneMatch"] = "*"
    try:
        client.put_object(**put_args)
        return True
    except ClientError as exc:
        conflict_codes = {
            "ConditionalRequestConflict",
            "PreconditionFailed",
            "412",
        }
        if atomic_create_strategy == _ATOMIC_CREATE_ALIYUN_FORBID_OVERWRITE:
            conflict_codes.add("FileAlreadyExists")
        elif atomic_create_strategy == _ATOMIC_CREATE_HUAWEI_FORBID_OVERWRITE:
            conflict_codes.update({"Conflict", "ObjectAlreadyExists", "409"})
        if _client_error_code(exc) in conflict_codes:
            return False
        if (
            atomic_create_strategy == _ATOMIC_CREATE_IF_NONE_MATCH
            and _client_error_code(exc) in {"NotImplemented", "XMinioInvalidRequest"}
        ):
            # Legacy MinIO does not support conditional PutObject. Callers use
            # this fallback only after the database Claim has serialized the
            # location and Kopia has initialized it. The persisted marker is
            # immediately read back and signature-verified by the ownership
            # service; this write is not used as a pre-initialization lock.
            put_args.pop("IfNoneMatch", None)
            try:
                client.head_object(Bucket=bucket, Key=key)
            except ClientError as probe_exc:
                if _client_error_code(probe_exc) not in {
                    "404",
                    "NoSuchKey",
                    "NotFound",
                    "XNoSuchKey",
                }:
                    raise S3ClientError(
                        _error_message(
                            "Unable to inspect repository ownership marker",
                            probe_exc,
                        )
                    ) from probe_exc
            except BotoCoreError as probe_exc:
                raise S3ClientError(
                    _error_message(
                        "Unable to inspect repository ownership marker",
                        probe_exc,
                    )
                ) from probe_exc
            else:
                return False
            try:
                client.put_object(**put_args)
                return True
            except (ClientError, BotoCoreError, ParamValidationError) as retry_exc:
                raise S3ClientError(
                    _error_message("Unable to claim repository ownership", retry_exc)
                ) from retry_exc
        raise S3ClientError(
            _error_message("Unable to claim repository ownership", exc)
        ) from exc
    except (BotoCoreError, ParamValidationError) as exc:
        raise S3ClientError(
            "The object store cannot atomically create the repository ownership marker."
        ) from exc


def _s3_atomic_create_strategy(*, platform: str | None, endpoint: str | None) -> str:
    """Select the Provider-specific atomic object creation contract.

    Older installations stored Aliyun OSS and Huawei OBS as ``custom``.
    Endpoint inference is deliberately limited to official Provider domains so
    arbitrary custom S3 gateways keep the standard conditional PutObject path.
    """
    normalized_platform = str(platform or "").strip().lower()
    if normalized_platform in {"", "custom"}:
        hostname = urlparse(endpoint_for_requests(endpoint)).hostname or ""
        normalized_hostname = hostname.rstrip(".").lower()
        if normalized_hostname == "aliyuncs.com" or normalized_hostname.endswith(
            ".aliyuncs.com"
        ):
            return _ATOMIC_CREATE_ALIYUN_FORBID_OVERWRITE
        if normalized_hostname == "myhuaweicloud.com" or normalized_hostname.endswith(
            ".myhuaweicloud.com"
        ):
            return _ATOMIC_CREATE_HUAWEI_FORBID_OVERWRITE
    return _PROVIDER_ATOMIC_CREATE_STRATEGIES.get(
        normalized_platform,
        _ATOMIC_CREATE_IF_NONE_MATCH,
    )


def _add_aliyun_forbid_overwrite_header(*, request, **_kwargs) -> None:
    """Apply Aliyun OSS's atomic create-only header before request signing."""
    request.headers["x-oss-forbid-overwrite"] = "true"


def _add_huawei_forbid_overwrite_header(*, request, **_kwargs) -> None:
    """Apply Huawei OBS's atomic create-only header before request signing."""
    request.headers["x-obs-forbid-overwrite"] = "true"


def list_s3_object_keys(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    prefix: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 30,
):
    """Yield every object key below a Prefix for create-time safety checks."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = str(item.get("Key") or "")
                if key:
                    yield key
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message("Unable to inspect repository object prefix", exc)
        ) from exc


def _prefix_holds_any_state(client, *, bucket: str, prefix: str = "") -> bool:
    """Return whether a Prefix holds objects, versions, or uploads.

    Legacy S3-compatible gateways (e.g. early MinIO releases) do not
    implement ListObjectVersions and report NotImplemented. The objects
    listing already proved the Prefix holds no current objects, so their
    response is treated as "no historical versions" rather than failing the
    whole probe.
    """
    objects = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
    if objects.get("Contents"):
        return True
    try:
        versions = client.list_object_versions(
            Bucket=bucket,
            Prefix=prefix,
            MaxKeys=1,
        )
    except ClientError as exc:
        if not _is_unsupported_s3_header_error(exc):
            raise
        versions = {}
    if versions.get("Versions") or versions.get("DeleteMarkers"):
        return True
    uploads = client.list_multipart_uploads(
        Bucket=bucket,
        Prefix=prefix,
        MaxUploads=1,
    )
    return bool(uploads.get("Uploads"))


def s3_prefix_has_any_state(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    prefix: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 30,
) -> bool:
    """Return whether a Prefix contains objects, versions, or uploads."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        return _prefix_holds_any_state(client, bucket=bucket, prefix=prefix)
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message("Unable to inspect repository object prefix", exc)
        ) from exc


def s3_prefix_contains_only_key(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    prefix: str,
    allowed_key: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 30,
) -> bool:
    """Return whether all current and historical Prefix state belongs to one key."""
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    try:
        object_pages = client.get_paginator("list_objects_v2")
        for page in object_pages.paginate(Bucket=bucket, Prefix=prefix):
            if any(
                item.get("Key") and item.get("Key") != allowed_key
                for item in page.get("Contents", [])
            ):
                return False
        try:
            version_pages = client.get_paginator("list_object_versions")
            for page in version_pages.paginate(Bucket=bucket, Prefix=prefix):
                if any(
                    item.get("Key") and item.get("Key") != allowed_key
                    for item in [
                        *page.get("Versions", []),
                        *page.get("DeleteMarkers", []),
                    ]
                ):
                    return False
        except ClientError as exc:
            if not _is_unsupported_s3_header_error(exc):
                raise
        uploads = client.list_multipart_uploads(
            Bucket=bucket,
            Prefix=prefix,
            MaxUploads=1,
        )
        return not bool(uploads.get("Uploads"))
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message("Unable to inspect legacy ownership residue", exc)
        ) from exc


def verify_s3_bucket_rw(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 15,
) -> dict:
    """Verify that the given bucket is readable and writable by performing
    head_bucket + put_object + delete_object using a probe key under
    ``.hfl-verify/<uuid>.tmp``.

    Returns a dict with ``bucket``, ``probe_key``, ``wrote`` and ``deleted`` on
    success. Raises :class:`S3ClientError` on any failure.
    """
    if not str(bucket or "").strip():
        raise S3ClientError("Bucket name is required for verification.")
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    probe_key = f".hfl-verify/{uuid.uuid4().hex}.tmp"
    body = b"hyperfilelens-verify"
    try:
        try:
            client.head_bucket(Bucket=bucket)
        except (BotoCoreError, ClientError) as exc:
            raise S3ClientError(
                _error_message(f"Unable to access bucket {bucket}", exc)
            ) from exc
        try:
            client.put_object(
                Bucket=bucket, Key=probe_key, Body=body, ContentLength=len(body)
            )
        except (BotoCoreError, ClientError) as exc:
            raise S3ClientError(
                _error_message(f"Unable to write to bucket {bucket}", exc)
            ) from exc
        try:
            client.delete_object(Bucket=bucket, Key=probe_key)
        except (BotoCoreError, ClientError) as exc:
            raise S3ClientError(
                _error_message(f"Unable to clean up probe object in {bucket}", exc)
            ) from exc
    except S3ClientError:
        # best-effort cleanup; ignore failures
        try:
            client.delete_object(Bucket=bucket, Key=probe_key)
        except Exception:
            pass
        raise
    return {"bucket": bucket, "probe_key": probe_key, "wrote": True, "deleted": True}


def delete_s3_prefix(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    prefix: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    ownership_marker_key: str,
    ownership_marker: dict[str, object],
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 30,
) -> dict[str, int | str]:
    """Delete one owned repository Prefix while retaining its marker last."""

    root_prefix = str(prefix or "").strip().replace("\\", "/").strip("/")
    normalized_prefix = f"{root_prefix}/" if root_prefix else ""
    normalized_marker_key = str(ownership_marker_key or "").strip().strip("/")
    expected_marker_key = (
        f"{normalized_prefix}{S3_OWNERSHIP_MARKER_PATH}"
        if normalized_prefix
        else S3_OWNERSHIP_MARKER_PATH
    )
    if normalized_marker_key != expected_marker_key:
        raise S3ClientError(
            "Repository ownership marker is outside the cleanup Prefix."
        )
    client = _client(
        endpoint=endpoint,
        region=region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        session_token=session_token,
        s3_url_style=s3_url_style,
        use_tls=use_tls,
        timeout_seconds=timeout_seconds,
    )
    return delete_s3_prefix_with_client(
        client=client, bucket=bucket, prefix=normalized_prefix,
        ownership_marker_key=normalized_marker_key, ownership_marker=ownership_marker,
    )


def delete_s3_prefix_with_client(
    *, client, bucket: str, prefix: str, ownership_marker_key: str,
    ownership_marker: dict[str, object], before_marker_delete=None,
    resume_marker_cleanup: bool = False,
) -> dict[str, int | str]:
    """Reuse marker-last cleanup with a trusted, renewable scoped SDK client.

    ``resume_marker_cleanup`` requires the caller's persisted proof that this
    same repository execution previously reached the marker-only phase. It
    never authorizes deletion of non-marker state without a live marker.
    """
    root_prefix = str(prefix or "").strip().replace("\\", "/").strip("/")
    normalized_prefix = f"{root_prefix}/" if root_prefix else ""
    normalized_marker_key = str(ownership_marker_key or "").strip().strip("/")
    expected_marker_key = (
        f"{normalized_prefix}{S3_OWNERSHIP_MARKER_PATH}"
        if normalized_prefix
        else S3_OWNERSHIP_MARKER_PATH
    )
    if normalized_marker_key != expected_marker_key:
        raise S3ClientError(
            "Repository ownership marker is outside the cleanup Prefix."
        )
    deleted_objects = 0
    deleted_versions = 0
    deleted_markers = 0
    aborted_uploads = 0
    seen_uploads: set[tuple[str, str]] = set()
    seen_version_batches: set[tuple[tuple[str, str], ...]] = set()
    seen_object_batches: set[tuple[str, ...]] = set()
    try:
        if not resume_marker_cleanup:
            _require_s3_cleanup_marker(
                client=client,
                bucket=bucket,
                key=normalized_marker_key,
                expected=ownership_marker,
            )
            while True:
                upload_paginator = client.get_paginator("list_multipart_uploads")
                page = next(
                    iter(
                        upload_paginator.paginate(
                            Bucket=bucket,
                            Prefix=normalized_prefix,
                        )
                    ),
                    {},
                )
                uploads = page.get("Uploads", [])
                if not uploads:
                    break
                aborted_this_page = 0
                for upload in uploads:
                    key = str(upload.get("Key") or "")
                    upload_id = str(upload.get("UploadId") or "")
                    if not key or not upload_id:
                        continue
                    identity = (key, upload_id)
                    if identity in seen_uploads:
                        continue
                    client.abort_multipart_upload(
                        Bucket=bucket, Key=key, UploadId=upload_id
                    )
                    seen_uploads.add(identity)
                    aborted_uploads += 1
                    aborted_this_page += 1
                if not aborted_this_page:
                    raise S3ClientError(
                        "Unable to make progress aborting repository multipart uploads."
                    )

            while True:
                version_entries, marker_entries = _next_s3_non_owner_version_batch(
                    client=client,
                    bucket=bucket,
                    prefix=normalized_prefix,
                    marker_key=normalized_marker_key,
                )
                if not version_entries and not marker_entries:
                    break
                fingerprint = tuple(
                    sorted(
                        (str(entry["Key"]), str(entry["VersionId"]))
                        for entry in version_entries + marker_entries
                    )
                )
                if fingerprint in seen_version_batches:
                    raise S3ClientError(
                        "Unable to make progress deleting repository object versions."
                    )
                seen_version_batches.add(fingerprint)
                for batch in _chunks(version_entries + marker_entries, 1000):
                    _delete_s3_entries(client=client, bucket=bucket, entries=batch)
                deleted_versions += len(version_entries)
                deleted_markers += len(marker_entries)

            while True:
                entries = _next_s3_non_owner_object_batch(
                    client=client,
                    bucket=bucket,
                    prefix=normalized_prefix,
                    marker_key=normalized_marker_key,
                )
                if not entries:
                    break
                fingerprint = tuple(sorted(str(entry["Key"]) for entry in entries))
                if fingerprint in seen_object_batches:
                    raise S3ClientError(
                        "Unable to make progress deleting repository objects."
                    )
                seen_object_batches.add(fingerprint)
                for batch in _chunks(entries, 1000):
                    _delete_s3_entries(client=client, bucket=bucket, entries=batch)
                deleted_objects += len(entries)

        _verify_s3_prefix_contains_only_marker(
            client=client,
            bucket=bucket,
            prefix=normalized_prefix,
            marker_key=normalized_marker_key,
        )
        if before_marker_delete is not None:
            before_marker_delete()
        marker_entries = _s3_marker_version_entries(
            client=client,
            bucket=bucket,
            key=normalized_marker_key,
        )
        if marker_entries is None:
            _delete_s3_entries(
                client=client,
                bucket=bucket,
                entries=[{"Key": normalized_marker_key}],
            )
            deleted_objects += 1
        else:
            for batch in _chunks(marker_entries, 1000):
                _delete_s3_entries(client=client, bucket=bucket, entries=batch)
            deleted_versions += sum(
                1 for entry in marker_entries if entry.get("_kind") == "version"
            )
            deleted_markers += sum(
                1 for entry in marker_entries if entry.get("_kind") == "marker"
            )
        _verify_s3_prefix_empty(
            client=client,
            bucket=bucket,
            prefix=normalized_prefix,
        )
    except (BotoCoreError, ClientError) as exc:
        raise S3ClientError(
            _error_message(
                f"Unable to delete repository prefix {normalized_prefix}", exc
            )
        ) from exc
    return {
        "bucket": bucket,
        "prefix": normalized_prefix,
        "deleted_objects": deleted_objects,
        "deleted_versions": deleted_versions,
        "deleted_markers": deleted_markers,
        "aborted_uploads": aborted_uploads,
    }


def delete_s3_bucket_if_empty(
    *,
    endpoint: str | None,
    region: str | None,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None = None,
    use_tls: bool = True,
    timeout_seconds: float = 30,
) -> dict[str, str]:
    """Best-effort deletion of an empty repository-owned bucket.

    This helper never raises: prefix cleanup remains the mandatory operation,
    while bucket cleanup is recorded as a secondary outcome on the task.
    """
    try:
        client = _client(
            endpoint=endpoint,
            region=region,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        session_token=session_token,
            s3_url_style=s3_url_style,
            use_tls=use_tls,
            timeout_seconds=timeout_seconds,
        )
        nonempty_reason = _bucket_nonempty_reason(client=client, bucket=bucket)
        if nonempty_reason:
            return {
                "bucket": bucket,
                "status": "skipped_not_empty",
                "reason": nonempty_reason,
            }
        client.delete_bucket(Bucket=bucket)
        return {"bucket": bucket, "status": "deleted", "reason": "bucket_empty"}
    except ClientError as exc:
        if _client_error_code(exc) in {"BucketNotEmpty", "BucketNotEmptyException"}:
            return {
                "bucket": bucket,
                "status": "skipped_not_empty",
                "reason": "bucket_became_non_empty",
            }
        return {
            "bucket": bucket,
            "status": "failed",
            "reason": _error_message(f"Unable to delete S3 bucket {bucket}", exc),
        }
    except BotoCoreError as exc:
        return {
            "bucket": bucket,
            "status": "failed",
            "reason": _error_message(f"Unable to delete S3 bucket {bucket}", exc),
        }


def _bucket_nonempty_reason(*, client, bucket: str) -> str:
    objects = client.list_objects_v2(Bucket=bucket, MaxKeys=1)
    if objects.get("Contents"):
        return "objects_present"
    try:
        versions = client.list_object_versions(Bucket=bucket, MaxKeys=1)
        if versions.get("Versions"):
            return "object_versions_present"
        if versions.get("DeleteMarkers"):
            return "delete_markers_present"
    except ClientError as exc:
        if not _is_unsupported_s3_header_error(exc):
            raise
    uploads = client.list_multipart_uploads(Bucket=bucket, MaxUploads=1)
    if uploads.get("Uploads"):
        return "multipart_uploads_present"
    return ""


def _chunks(items: list[dict], size: int):
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _next_s3_non_owner_version_batch(
    *, client, bucket: str, prefix: str, marker_key: str
) -> tuple[list[dict], list[dict]]:
    for page in _s3_list_object_version_pages(
        client=client, bucket=bucket, prefix=prefix
    ):
        versions = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for item in page.get("Versions", [])
            if item.get("Key")
            and item.get("VersionId")
            and item.get("Key") != marker_key
        ]
        markers = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for item in page.get("DeleteMarkers", [])
            if item.get("Key")
            and item.get("VersionId")
            and item.get("Key") != marker_key
        ]
        if versions or markers:
            return versions, markers
    return [], []


def _next_s3_non_owner_object_batch(
    *, client, bucket: str, prefix: str, marker_key: str
) -> list[dict]:
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        entries = [
            {"Key": item["Key"]}
            for item in page.get("Contents", [])
            if item.get("Key") and item.get("Key") != marker_key
        ]
        if entries:
            return entries
    return []


def _delete_s3_entries(*, client, bucket: str, entries: list[dict]) -> None:
    entries = [
        {key: value for key, value in entry.items() if not key.startswith("_")}
        for entry in entries
    ]
    try:
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": entries, "Quiet": True},
        )
    except ClientError as exc:
        if not is_s3_batch_delete_compatibility_error(exc):
            raise
        for entry in entries:
            client.delete_object(Bucket=bucket, **entry)
        return
    errors = response.get("Errors") if isinstance(response, dict) else None
    if errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        code = str(first.get("Code") or "DeleteFailed")
        message = str(
            first.get("Message") or "S3 rejected one or more object deletions."
        )
        raise S3ClientError(f"Unable to delete repository objects: {code}: {message}")


def _require_s3_cleanup_marker(
    *, client, bucket: str, key: str, expected: dict[str, object]
) -> None:
    try:
        response = client.get_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        raise S3ClientError(
            "Repository ownership marker is missing or unreadable; physical data was retained."
        ) from exc
    body = response.get("Body") if isinstance(response, dict) else None
    if body is None:
        raise S3ClientError("Repository ownership marker is unreadable.")
    try:
        payload = json.loads(body.read().decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise S3ClientError("Repository ownership marker is invalid.") from exc
    finally:
        close = getattr(body, "close", None)
        if callable(close):
            close()
    if not isinstance(payload, dict) or any(
        payload.get(key_name) != expected.get(key_name)
        for key_name in (
            "deployment_uuid",
            "repository_uuid",
            "location_digest",
            "format_version",
            "signature",
        )
    ):
        raise S3ClientError(
            "Repository ownership belongs to another repository; physical data was retained."
        )


def _s3_marker_version_entries(*, client, bucket: str, key: str) -> list[dict] | None:
    entries: list[dict] = []
    for page in _s3_list_object_version_pages(
        client=client, bucket=bucket, prefix=key
    ):
        entries.extend(
            {
                "Key": item["Key"],
                "VersionId": item["VersionId"],
                "_kind": "version",
            }
            for item in page.get("Versions", [])
            if item.get("Key") == key and item.get("VersionId")
        )
        entries.extend(
            {
                "Key": item["Key"],
                "VersionId": item["VersionId"],
                "_kind": "marker",
            }
            for item in page.get("DeleteMarkers", [])
            if item.get("Key") == key and item.get("VersionId")
        )
    return entries or None


def _verify_s3_prefix_contains_only_marker(
    *, client, bucket: str, prefix: str, marker_key: str
) -> None:
    for page in _s3_list_object_version_pages(
        client=client, bucket=bucket, prefix=prefix
    ):
        entries = [
            *page.get("Versions", []),
            *page.get("DeleteMarkers", []),
        ]
        if any(item.get("Key") != marker_key for item in entries):
            raise S3ClientError(
                "Repository Prefix still contains object versions before marker cleanup."
            )
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        if any(
            item.get("Key") and item.get("Key") != marker_key
            for item in page.get("Contents", [])
        ):
            raise S3ClientError(
                "Repository Prefix still contains objects before marker cleanup."
            )
    uploads = client.list_multipart_uploads(
        Bucket=bucket,
        Prefix=prefix,
        MaxUploads=1,
    )
    if uploads.get("Uploads"):
        raise S3ClientError(
            "Repository Prefix still contains multipart uploads before marker cleanup."
        )


def _is_unsupported_s3_header_error(exc: ClientError) -> bool:
    if _client_error_code(exc) != "NotImplemented":
        return False
    message = str(exc.response.get("Error", {}).get("Message") or "").lower()
    return "header you provided implies functionality" in message


def _s3_list_object_versions(*, client, bucket: str, prefix: str) -> dict:
    """Call list_object_versions, treating unsupported versioning as empty.

    Some S3-compatible backends (e.g. Huawei Cloud OBS without versioning,
    or older MinIO configurations) return NotImplemented for
    ListObjectVersions. We treat that as "no versions" so deletion can fall
    back to the non-versioned object cleanup path.
    """
    try:
        return client.list_object_versions(Bucket=bucket, Prefix=prefix, MaxKeys=1)
    except ClientError as exc:
        if _is_unsupported_s3_header_error(exc):
            logger.debug(
                "list_object_versions not supported for %s/%s, treating as empty",
                bucket,
                prefix,
            )
            return {}
        raise


def _s3_list_object_version_pages(*, client, bucket: str, prefix: str):
    """Paginator for list_object_versions with NotImplemented fallback."""
    paginator = client.get_paginator("list_object_versions")
    try:
        yield from paginator.paginate(Bucket=bucket, Prefix=prefix)
    except ClientError as exc:
        if _is_unsupported_s3_header_error(exc):
            logger.debug(
                "list_object_versions paginator not supported for %s/%s",
                bucket,
                prefix,
            )
            return
        raise


def _verify_s3_prefix_empty(*, client, bucket: str, prefix: str) -> None:
    versions = _s3_list_object_versions(
        client=client, bucket=bucket, prefix=prefix
    )
    if versions.get("Versions") or versions.get("DeleteMarkers"):
        raise S3ClientError(
            "Repository object prefix still contains object versions after cleanup."
        )
    objects = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
    if objects.get("Contents"):
        raise S3ClientError(
            "Repository object prefix still contains objects after cleanup."
        )
    uploads = client.list_multipart_uploads(Bucket=bucket, Prefix=prefix, MaxUploads=1)
    if uploads.get("Uploads"):
        raise S3ClientError(
            "Repository object prefix still contains multipart uploads after cleanup."
        )


def _register_list_buckets_region_parser(client) -> None:
    client.meta.events.register(
        "after-call.s3.ListBuckets",
        _merge_list_buckets_regions,
        unique_id="hfl-list-buckets-regions",
    )


def _register_huawei_bucket_location_compatibility(client) -> None:
    # Botocore forces path-style specifically for GetBucketLocation because
    # that is safer for AWS when the Bucket Region is unknown. Huawei OBS
    # requires virtual-hosted addressing for this operation instead.
    client.meta.events.register_last(
        "before-endpoint-resolution.s3",
        _force_virtual_hosted_bucket_location,
        unique_id="hfl-huawei-bucket-location-addressing",
    )
    # Botocore's built-in handler only reads the XML root text. Huawei may
    # wrap the value in a LocationConstraint child, so restore it from the
    # raw response after Botocore has run its parser.
    client.meta.events.register_last(
        "after-call.s3.GetBucketLocation",
        _merge_huawei_bucket_location,
        unique_id="hfl-huawei-bucket-location-response",
    )


def _force_virtual_hosted_bucket_location(builtins, model, **_kwargs) -> None:
    if model.name == "GetBucketLocation":
        builtins[EndpointResolverBuiltins.AWS_S3_FORCE_PATH_STYLE] = False


def _merge_huawei_bucket_location(parsed, http_response, **_kwargs) -> None:
    if not isinstance(parsed, dict):
        return
    if int(getattr(http_response, "status_code", 0) or 0) >= 300:
        return
    response_body = getattr(http_response, "content", b"")
    if not response_body:
        return
    try:
        region = _bucket_location_from_xml(response_body)
    except (ElementTree.ParseError, TypeError, ValueError):
        logger.warning("Unable to parse Huawei Bucket Location response XML")
        return
    if region:
        parsed["LocationConstraint"] = region


def _bucket_location_from_xml(response_body: bytes | str) -> str | None:
    root = ElementTree.fromstring(response_body)
    for element in root.iter():
        if _xml_local_name(element.tag) not in {
            "LocationConstraint",
            "Location",
            "Region",
        }:
            continue
        region = str(element.text or "").strip()
        if region:
            return region
    return str(root.text or "").strip() or None


def _merge_list_buckets_regions(parsed, http_response, **_kwargs) -> None:
    """Restore vendor ListBuckets Region fields discarded by Botocore."""
    if not isinstance(parsed, dict):
        return
    if int(getattr(http_response, "status_code", 0) or 0) >= 300:
        return
    response_body = getattr(http_response, "content", b"")
    if not response_body:
        return
    try:
        raw_regions = _list_buckets_regions_from_xml(response_body)
    except (ElementTree.ParseError, TypeError, ValueError):
        logger.warning("Unable to parse vendor Region fields from ListBuckets XML")
        return
    for item in parsed.get("Buckets", []):
        if not isinstance(item, dict) or _bucket_region_value(item):
            continue
        name = str(item.get("Name") or "").strip()
        field_and_region = raw_regions.get(name)
        if field_and_region:
            field, region = field_and_region
            item[field] = region


def _list_buckets_regions_from_xml(
    response_body: bytes | str,
) -> dict[str, tuple[str, str]]:
    root = ElementTree.fromstring(response_body)
    regions: dict[str, tuple[str, str]] = {}
    for bucket_element in root.iter():
        if _xml_local_name(bucket_element.tag) != "Bucket":
            continue
        values: dict[str, str] = {}
        for child in bucket_element:
            field = _xml_local_name(child.tag)
            if field not in {"Name", "BucketRegion", "Location", "Region"}:
                continue
            value = str(child.text or "").strip()
            if value:
                values[field] = value
        name = values.get("Name", "")
        if not name:
            continue
        for field in ("BucketRegion", "Location", "Region"):
            region = values.get(field)
            if region:
                regions[name] = (field, region)
                break
    return regions


def _xml_local_name(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _list_bucket_summaries(
    client,
    *,
    request_args: dict | None = None,
) -> list[BucketSummary]:
    args = dict(request_args or {})
    summaries: list[BucketSummary] = []
    seen_tokens: set[str] = set()
    while True:
        response = client.list_buckets(**args)
        for item in response.get("Buckets", []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "").strip()
            if not name:
                continue
            summaries.append(
                BucketSummary(name=name, region_id=_bucket_region_value(item))
            )
        continuation_token = str(
            response.get("ContinuationToken")
            or response.get("NextContinuationToken")
            or ""
        ).strip()
        if not continuation_token or continuation_token in seen_tokens:
            return summaries
        seen_tokens.add(continuation_token)
        args["ContinuationToken"] = continuation_token


def _resolve_matching_bucket_regions(
    *,
    client,
    platform: str,
    expected_region: str,
    buckets: list[BucketSummary],
) -> list[BucketSummary]:
    matched: list[BucketSummary] = []
    worker_count = min(BUCKET_REGION_LOOKUP_WORKERS, len(buckets))
    with ThreadPoolExecutor(
        max_workers=worker_count,
        thread_name_prefix="s3-bucket-region",
    ) as executor:
        pending = {
            executor.submit(
                _get_bucket_region,
                client=client,
                platform=platform,
                bucket=summary.name,
            ): summary
            for summary in buckets
        }
        for future in as_completed(pending):
            summary = pending[future]
            try:
                actual_region = future.result()
            except (BotoCoreError, ClientError) as exc:
                error_code, http_status, request_id = _bucket_region_error_details(exc)
                logger.warning(
                    "Unable to resolve S3 bucket Region; bucket excluded "
                    "platform=%s bucket=%s error_code=%s http_status=%s request_id=%s",
                    platform,
                    summary.name,
                    error_code,
                    http_status,
                    request_id,
                )
                continue
            if not actual_region:
                logger.warning(
                    "S3 bucket Location response has no Region; bucket excluded "
                    "platform=%s bucket=%s",
                    platform,
                    summary.name,
                )
                continue
            if _bucket_region_matches(
                platform=platform,
                expected=expected_region,
                actual=actual_region,
            ):
                matched.append(
                    BucketSummary(name=summary.name, region_id=actual_region)
                )
    return matched


def _get_bucket_region(*, client, platform: str, bucket: str) -> str | None:
    try:
        response = client.get_bucket_location(Bucket=bucket)
    except ClientError as exc:
        response_region = _bucket_region_from_error(exc)
        if response_region:
            return response_region
        raise
    return _bucket_region_value(response, platform=platform)


def _bucket_region_value(
    payload: dict,
    *,
    platform: str = "",
) -> str | None:
    for field in _BUCKET_REGION_FIELDS:
        if field not in payload:
            continue
        value = str(payload.get(field) or "").strip()
        if value:
            return value
        if platform == "aws" and field == "LocationConstraint":
            return "us-east-1"
    return None


def _bucket_region_from_error(exc: ClientError) -> str | None:
    response = exc.response if isinstance(exc.response, dict) else {}
    error = response.get("Error") if isinstance(response.get("Error"), dict) else {}
    region = _bucket_region_value(error)
    if region:
        return region
    for field in ("Endpoint", "endpoint"):
        endpoint = str(error.get(field) or "").strip()
        if endpoint:
            return endpoint
    metadata = (
        response.get("ResponseMetadata")
        if isinstance(response.get("ResponseMetadata"), dict)
        else {}
    )
    headers = (
        metadata.get("HTTPHeaders")
        if isinstance(metadata.get("HTTPHeaders"), dict)
        else {}
    )
    normalized_headers = {str(key).lower(): value for key, value in headers.items()}
    for key in (
        "x-amz-bucket-region",
        "x-oss-bucket-region",
        "x-obs-bucket-region",
        "x-obs-bucket-location",
    ):
        value = str(normalized_headers.get(key) or "").strip()
        if value:
            return value
    return None


def _bucket_region_matches(*, platform: str, expected: str, actual: str) -> bool:
    return _canonical_bucket_region(platform, expected) == _canonical_bucket_region(
        platform, actual
    )


def _canonical_bucket_region(platform: str, value: object) -> str:
    normalized_platform = str(platform or "").strip().lower()
    raw = str(value or "").strip().lower().rstrip(".")
    if normalized_platform == "aws":
        if not raw or raw == "us":
            return "us-east-1"
        if raw == "eu":
            return "eu-west-1"
        return raw
    if normalized_platform == "aliyun":
        host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or raw
        labels = host.split(".")
        if "aliyuncs" in labels and labels.index("aliyuncs") > 0:
            region_label = labels[labels.index("aliyuncs") - 1]
        else:
            region_label = next(
                (label for label in labels if label.startswith("oss-")),
                labels[0],
            )
        if region_label.endswith("-internal"):
            region_label = region_label.removesuffix("-internal")
        return (
            region_label if region_label.startswith("oss-") else f"oss-{region_label}"
        )
    if normalized_platform == "huaweicloud":
        host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or raw
        parts = host.split(".")
        if "obs" in parts:
            obs_index = len(parts) - 1 - parts[::-1].index("obs")
            if len(parts) > obs_index + 1:
                return parts[obs_index + 1]
    return raw


def _sorted_bucket_names(summaries) -> list[str]:
    return sorted({summary.name for summary in summaries if summary.name})


def _bucket_region_error_details(exc: Exception) -> tuple[str, str, str]:
    if isinstance(exc, ClientError):
        response = exc.response if isinstance(exc.response, dict) else {}
        metadata = (
            response.get("ResponseMetadata")
            if isinstance(response.get("ResponseMetadata"), dict)
            else {}
        )
        headers = (
            metadata.get("HTTPHeaders")
            if isinstance(metadata.get("HTTPHeaders"), dict)
            else {}
        )
        normalized_headers = {str(key).lower(): value for key, value in headers.items()}
        request_id = str(
            metadata.get("RequestId")
            or normalized_headers.get("x-amz-request-id")
            or normalized_headers.get("x-oss-request-id")
            or normalized_headers.get("x-obs-request-id")
            or "-"
        )
        return (
            _client_error_code(exc) or "ClientError",
            str(metadata.get("HTTPStatusCode") or "-"),
            request_id,
        )
    return type(exc).__name__, "-", "-"


def _client(
    *,
    endpoint: str | None,
    region: str | None,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    s3_url_style: str | None,
    use_tls: bool,
    timeout_seconds: float,
):
    endpoint_url = endpoint_for_requests(endpoint, use_tls=use_tls)
    normalized_region = (region or "").strip() or "us-east-1"
    try:
        address_style = boto3_s3_addressing_style(s3_url_style)
    except ValueError as exc:
        raise S3ClientError(str(exc)) from exc
    from .repository_health_budget import health_budget_active, remaining_health_seconds

    timeout_seconds = remaining_health_seconds(timeout_seconds)
    config = Config(
        signature_version="s3v4",
        connect_timeout=timeout_seconds,
        read_timeout=timeout_seconds,
        max_pool_connections=BUCKET_REGION_LOOKUP_WORKERS,
        retries={"max_attempts": 0 if health_budget_active() else 1},
        s3={"addressing_style": address_style},
        # Some S3-compatible endpoints reject botocore's optional checksum
        # headers on multi-object deletion. Keep checksums for operations whose
        # protocol requires them, without sending optional SDK checksum headers.
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    client = boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=normalized_region,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        aws_session_token=session_token or None,
        use_ssl=endpoint_url.startswith("https://"),
        verify=endpoint_url.startswith("https://"),
        config=config,
    )
    # DeleteObjects requires Content-MD5 across the common S3 compatibility
    # baseline. Newer Botocore versions send CRC32 instead, which AWS accepts
    # but Alibaba OSS reports as MissingArgument. Add MD5 before SigV4 signing
    # while retaining Botocore's checksum for providers that support it.
    register_s3_delete_objects_compatibility(client)
    return client


def _create_bucket_configuration(region: str | None) -> dict[str, str] | None:
    normalized = (region or "").strip()
    if not normalized or normalized == "us-east-1":
        return None
    return {"LocationConstraint": normalized}


def _client_error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code") or "")


def _error_message(prefix: str, exc: Exception) -> str:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = str(error.get("Code") or "")
        message = str(error.get("Message") or "")
        suffix = ": ".join(part for part in [code, message] if part)
        if suffix:
            return f"{prefix}: {suffix}"
    return f"{prefix}: {exc}"
