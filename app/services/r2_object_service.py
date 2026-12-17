import time
from typing import Any, Dict, Optional, Tuple
from uuid   import UUID

import boto3
from botocore.config     import Config
from botocore.exceptions import ClientError
from fastapi             import HTTPException, status

from app.core.config            import settings
from app.core.db                import getStaticSession
from app.core.enum              import AUTH_TYPE_ENUM, STATUS_CODE_ENUM, TRAFFIC_TYPE_ENUM
from app.core.log               import logger
from app.core.security          import decrypt_secret
from app.models.auth_model      import CREDENTIAL_BASIC_MODEL, SYSTEM_CREDENTIAL_MODEL, SYSTEM_MODEL
from app.models.base_data_model import STORAGE_ACCOUNT_MODEL

R2_SYSTEM_CODE = "CLOUDFLARE_R2"
_CACHE_TTL     = 300  # seconds


class R2ObjectService:
    """Cloudflare R2 S3-compatible object storage service (multi-account aware).

    Resolution order:
      1. Explicit `storage_account_id` in `base_data.storage_account` (allows reading
         existing files from an older/inactive account with zero data conflicts).
      2. Default active account in `base_data.storage_account` (`is_default = true`).
      3. Legacy `auth.system` + `auth.credential_basic` (`CLOUDFLARE_R2`).
      4. `.env` settings fallback.
    """

    _client            = None
    _cached_config     : Optional[Dict[str, Any]]                        = None
    _cache_expires_at  : float                                           = 0.0
    _account_cache     : Dict[str, Tuple[Any, Dict[str, Any], float]]    = {}


    @classmethod
    def invalidate_cache(cls, storage_account_id: Optional[UUID] = None) -> None:
        """Clear cached R2 config & boto3 clients after an admin updates storage settings."""
        cls._client           = None
        cls._cached_config    = None
        cls._cache_expires_at = 0.0
        if storage_account_id is not None:
            cls._account_cache.pop(str(storage_account_id), None)
        else:
            cls._account_cache.clear()


    @staticmethod
    def _row_to_config(acc: STORAGE_ACCOUNT_MODEL) -> Dict[str, Any]:
        endpoint_url = (acc.endpoint_url or "").strip()
        if not endpoint_url and acc.account_id:
            endpoint_url = f"https://{acc.account_id.strip()}.r2.cloudflarestorage.com"
        return {
            "storage_account_id"         : acc.id
            , "account_code"             : acc.code
            , "endpoint_url"             : endpoint_url
            , "access_key_id"            : acc.access_key_id
            , "secret_access_key"        : decrypt_secret(acc.secret_access_key_enc)
            , "bucket_name"              : acc.bucket_name or settings.R2_BUCKET_NAME
            , "region"                   : acc.region or settings.R2_REGION or "auto"
            , "presigned_expire_seconds" : int(acc.presigned_expire_seconds or settings.R2_PRESIGNED_EXPIRE_SECONDS)
        }


    @classmethod
    def _load_account_by_id(cls, storage_account_id: UUID) -> Optional[Dict[str, Any]]:
        try:
            session = getStaticSession()
            try:
                acc = (
                    session.query(STORAGE_ACCOUNT_MODEL)
                    .filter(
                        STORAGE_ACCOUNT_MODEL.id == storage_account_id
                        , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
                    )
                    .first()
                )
                return cls._row_to_config(acc) if acc else None
            finally:
                session.close()
        except Exception as db_error:
            logger.warn(f"R2ObjectService._load_account_by_id: failed ({str(db_error)})")
            return None


    @classmethod
    def _load_config_from_db(cls) -> Optional[Dict[str, Any]]:
        try:
            session = getStaticSession()
            try:
                # 1. Primary: base_data.storage_account (default active account, or first active account)
                acc = (
                    session.query(STORAGE_ACCOUNT_MODEL)
                    .filter(
                        STORAGE_ACCOUNT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                        , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
                    )
                    .order_by(STORAGE_ACCOUNT_MODEL.is_default.desc(), STORAGE_ACCOUNT_MODEL.created_datetime.asc())
                    .first()
                )
                if acc:
                    return cls._row_to_config(acc)

                # 2. Legacy fallback: auth.system + auth.credential_basic (CLOUDFLARE_R2)
                system = (
                    session.query(SYSTEM_MODEL)
                    .filter(
                        SYSTEM_MODEL.code == R2_SYSTEM_CODE
                        , SYSTEM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                        , SYSTEM_MODEL.deleted_datetime.is_(None)
                    )
                    .first()
                )
                if not system:
                    return None

                cred = (
                    session.query(CREDENTIAL_BASIC_MODEL)
                    .join(
                        SYSTEM_CREDENTIAL_MODEL
                        , (SYSTEM_CREDENTIAL_MODEL.system_code == CREDENTIAL_BASIC_MODEL.system_code)
                        & (SYSTEM_CREDENTIAL_MODEL.traffic_type == TRAFFIC_TYPE_ENUM.OUTBOUND.value)
                        & (SYSTEM_CREDENTIAL_MODEL.auth_type_code == AUTH_TYPE_ENUM.BASIC.value)
                        & (SYSTEM_CREDENTIAL_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
                        & (SYSTEM_CREDENTIAL_MODEL.deleted_datetime.is_(None))
                    )
                    .filter(
                        CREDENTIAL_BASIC_MODEL.system_code == R2_SYSTEM_CODE
                        , CREDENTIAL_BASIC_MODEL.traffic_type == TRAFFIC_TYPE_ENUM.OUTBOUND.value
                        , CREDENTIAL_BASIC_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                        , CREDENTIAL_BASIC_MODEL.deleted_datetime.is_(None)
                    )
                    .first()
                )
                if not cred or not cred.username or not cred.password:
                    return None

                meta = system.metadata_json or {}
                endpoint_url = system.base_url or meta.get("endpoint_url") or ""
                if not endpoint_url and meta.get("account_id"):
                    endpoint_url = f"https://{meta['account_id']}.r2.cloudflarestorage.com"

                return {
                    "storage_account_id"         : None
                    , "endpoint_url"             : endpoint_url
                    , "access_key_id"            : cred.username
                    , "secret_access_key"        : cred.password
                    , "bucket_name"              : meta.get("bucket_name") or settings.R2_BUCKET_NAME
                    , "region"                   : meta.get("region") or settings.R2_REGION or "auto"
                    , "presigned_expire_seconds" : int(meta.get("presigned_expire_seconds") or settings.R2_PRESIGNED_EXPIRE_SECONDS)
                }
            finally:
                session.close()
        except Exception as db_error:
            logger.warn(f"R2ObjectService._load_config_from_db: falling back to .env ({str(db_error)})")
            return None


    @classmethod
    def resolve_config(cls, storage_account_id: Optional[UUID] = None) -> Dict[str, Any]:
        """Return R2 config for a specific storage_account_id or the default account (DB -> .env)."""
        now = time.monotonic()
        if storage_account_id is not None:
            cache_key = str(storage_account_id)
            cached = cls._account_cache.get(cache_key)
            if cached is not None and now < cached[2]:
                return cached[1]
            acc_cfg = cls._load_account_by_id(storage_account_id)
            if acc_cfg and acc_cfg.get("endpoint_url"):
                cls._account_cache[cache_key] = (None, acc_cfg, now + _CACHE_TTL)
                return acc_cfg

        if cls._cached_config is not None and now < cls._cache_expires_at:
            return cls._cached_config

        db_config = cls._load_config_from_db()
        if db_config and db_config.get("endpoint_url"):
            cls._cached_config    = db_config
            cls._cache_expires_at = now + _CACHE_TTL
            cls._client           = None
            return db_config

        endpoint_url = settings.R2_ENDPOINT_URL
        if not endpoint_url and settings.R2_ACCOUNT_ID:
            endpoint_url = f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"

        env_config = {
            "storage_account_id"         : None
            , "endpoint_url"             : endpoint_url
            , "access_key_id"            : settings.R2_ACCESS_KEY_ID
            , "secret_access_key"        : settings.R2_SECRET_ACCESS_KEY
            , "bucket_name"              : settings.R2_BUCKET_NAME
            , "region"                   : settings.R2_REGION or "auto"
            , "presigned_expire_seconds" : settings.R2_PRESIGNED_EXPIRE_SECONDS
        }
        cls._cached_config    = env_config
        cls._cache_expires_at = now + _CACHE_TTL
        return env_config


    @staticmethod
    def _build_s3_client(cfg: Dict[str, Any]):
        if not cfg.get("endpoint_url") or not cfg.get("access_key_id") or not cfg.get("secret_access_key"):
            logger.error("R2ObjectService._build_s3_client: Cloudflare R2 credentials are not configured.")
            raise HTTPException(
                status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
                , detail    = "Cloudflare R2 credentials are not configured."
            )
        return boto3.client(
            "s3"
            , endpoint_url          = cfg["endpoint_url"]
            , aws_access_key_id     = cfg["access_key_id"]
            , aws_secret_access_key = cfg["secret_access_key"]
            , region_name           = cfg.get("region") or "auto"
            , config                = Config(signature_version = "s3v4")
        )


    @classmethod
    def _get_client(cls, storage_account_id: Optional[UUID] = None) -> Tuple[Any, Dict[str, Any]]:
        now = time.monotonic()
        if storage_account_id is not None:
            cache_key = str(storage_account_id)
            cached = cls._account_cache.get(cache_key)
            if cached is not None and cached[0] is not None and now < cached[2]:
                return cached[0], cached[1]
            cfg    = cls.resolve_config(storage_account_id = storage_account_id)
            client = cls._build_s3_client(cfg)
            cls._account_cache[cache_key] = (client, cfg, now + _CACHE_TTL)
            return client, cfg

        cfg = cls.resolve_config()
        if cls._client is not None:
            return cls._client, cfg
        cls._client = cls._build_s3_client(cfg)
        return cls._client, cfg


    @classmethod
    def test_connection(
        cls
        , endpoint_url      : str
        , access_key_id     : str
        , secret_access_key : str
        , bucket_name       : str
        , region            : str = "auto"
    ) -> Tuple[bool, str]:
        """Verify credentials and bucket reachability via S3 head_bucket."""
        try:
            client = cls._build_s3_client({
                "endpoint_url"        : endpoint_url
                , "access_key_id"     : access_key_id
                , "secret_access_key" : secret_access_key
                , "region"            : region or "auto"
            })
            client.head_bucket(Bucket = bucket_name)
            return True, f"Connected to bucket '{bucket_name}' successfully."
        except HTTPException as exc:
            return False, str(exc.detail)
        except ClientError as exc:
            err = exc.response.get("Error", {})
            return False, f"{err.get('Code', 'ClientError')}: {err.get('Message', str(exc))}"
        except Exception as exc:
            return False, str(exc)


    @classmethod
    def upload_bytes(
        cls
        , object_key         : str
        , data               : bytes
        , content_type       : str = "application/octet-stream"
        , bucket             : Optional[str]  = None
        , storage_account_id : Optional[UUID] = None
    ) -> str:
        client, cfg = cls._get_client(storage_account_id = storage_account_id)
        bucket_name = bucket or cfg["bucket_name"]
        try:
            client.put_object(
                Bucket        = bucket_name
                , Key         = object_key
                , Body        = data
                , ContentType = content_type
            )
            logger.info(
                "R2ObjectService.upload_bytes: uploaded"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
                , f"size: {len(data)}"
            )
            return object_key
        except ClientError as exc:
            logger.error(
                "R2ObjectService.upload_bytes: upload failed"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
                , f"error: {exc}"
            )
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = f"Failed to upload object to R2: {exc}"
            )


    @classmethod
    def get_object_bytes(
        cls
        , object_key         : str
        , bucket             : Optional[str]  = None
        , storage_account_id : Optional[UUID] = None
    ) -> bytes:
        client, cfg = cls._get_client(storage_account_id = storage_account_id)
        bucket_name = bucket or cfg["bucket_name"]
        try:
            resp = client.get_object(Bucket = bucket_name, Key = object_key)
            return resp["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                logger.warn(
                    "R2ObjectService.get_object_bytes: object not found"
                    , f"bucket: {bucket_name}"
                    , f"key: {object_key}"
                )
                raise HTTPException(
                    status_code = status.HTTP_404_NOT_FOUND
                    , detail    = "File not found in R2 storage."
                )
            logger.error(
                "R2ObjectService.get_object_bytes: read failed"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
                , f"error: {exc}"
            )
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = f"Failed to read object from R2: {exc}"
            )


    @classmethod
    def delete_object(
        cls
        , object_key         : str
        , bucket             : Optional[str]  = None
        , storage_account_id : Optional[UUID] = None
    ) -> None:
        client, cfg = cls._get_client(storage_account_id = storage_account_id)
        bucket_name = bucket or cfg["bucket_name"]
        try:
            client.delete_object(Bucket = bucket_name, Key = object_key)
            logger.info(
                "R2ObjectService.delete_object: deleted"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
            )
        except ClientError as exc:
            logger.error(
                "R2ObjectService.delete_object: delete failed"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
                , f"error: {exc}"
            )
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = f"Failed to delete object from R2: {exc}"
            )


    @classmethod
    def generate_presigned_url(
        cls
        , object_key         : str
        , expires_in         : Optional[int]  = None
        , bucket             : Optional[str]  = None
        , disposition        : str            = "inline"
        , filename           : Optional[str]  = None
        , storage_account_id : Optional[UUID] = None
    ) -> str:
        client, cfg = cls._get_client(storage_account_id = storage_account_id)
        bucket_name = bucket or cfg["bucket_name"]
        params      = {
            "Bucket" : bucket_name
            , "Key"  : object_key
        }
        if filename:
            params["ResponseContentDisposition"] = f'{disposition}; filename="{filename}"'
        try:
            return client.generate_presigned_url(
                ClientMethod = "get_object"
                , Params     = params
                , ExpiresIn  = expires_in or cfg["presigned_expire_seconds"]
            )
        except ClientError as exc:
            logger.error(
                "R2ObjectService.generate_presigned_url: failed"
                , f"bucket: {bucket_name}"
                , f"key: {object_key}"
                , f"error: {exc}"
            )
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = f"Failed to generate presigned URL: {exc}"
            )
