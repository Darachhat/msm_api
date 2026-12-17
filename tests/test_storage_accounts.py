from pathlib import Path
import sys
from uuid    import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.security             import decrypt_secret, encrypt_secret, mask_secret
from app.services.r2_object_service import R2ObjectService


def test_secret_encryption_roundtrip_and_mask():
    plain = "super-secret-r2-key-9876"
    enc   = encrypt_secret(plain)
    assert enc.startswith("enc:")
    assert plain not in enc
    assert decrypt_secret(enc) == plain
    # Idempotent if already encrypted
    assert encrypt_secret(enc) == enc
    # Legacy plaintext fallback
    assert decrypt_secret("legacy-plain") == "legacy-plain"
    # Mask keeps only last 4 chars
    assert mask_secret(plain) == "••••••••9876"


def test_r2_multi_account_resolution_and_cache_invalidation(monkeypatch):
    R2ObjectService.invalidate_cache()
    acc_a = uuid4()
    acc_b = uuid4()

    db_accounts = {
        acc_a: {
            "storage_account_id"         : acc_a
            , "endpoint_url"             : "https://acct-a.r2.cloudflarestorage.com"
            , "access_key_id"            : "key-a"
            , "secret_access_key"        : "secret-a"
            , "bucket_name"              : "bucket-a"
            , "region"                   : "auto"
            , "presigned_expire_seconds" : 3600
        }
        , acc_b: {
            "storage_account_id"         : acc_b
            , "endpoint_url"             : "https://acct-b.r2.cloudflarestorage.com"
            , "access_key_id"            : "key-b"
            , "secret_access_key"        : "secret-b"
            , "bucket_name"              : "bucket-b"
            , "region"                   : "auto"
            , "presigned_expire_seconds" : 1800
        }
    }

    monkeypatch.setattr(R2ObjectService, "_load_account_by_id", classmethod(lambda cls, aid: db_accounts.get(aid)))
    monkeypatch.setattr(R2ObjectService, "_load_config_from_db", classmethod(lambda cls: db_accounts[acc_b]))

    # Default resolves to account B
    default_cfg = R2ObjectService.resolve_config()
    assert default_cfg["bucket_name"] == "bucket-b"
    assert default_cfg["storage_account_id"] == acc_b

    # Reading an older file owned by account A resolves to account A without conflict
    old_file_cfg = R2ObjectService.resolve_config(storage_account_id = acc_a)
    assert old_file_cfg["bucket_name"] == "bucket-a"
    assert old_file_cfg["endpoint_url"] == "https://acct-a.r2.cloudflarestorage.com"

    # Invalidate cache cleanly
    R2ObjectService.invalidate_cache(acc_a)
    assert str(acc_a) not in R2ObjectService._account_cache
