"""MinIO-compatible object storage used for generated report artifacts."""
import io
import os
from functools import lru_cache
from urllib.parse import urlparse


class ObjectStorage:
    def __init__(self, client, bucket):
        self.client = client
        self.bucket = bucket

    def ensure_bucket(self):
        if not self.client.bucket_exists(self.bucket):
            self.client.make_bucket(self.bucket)

    def put_bytes(self, key, data, content_type="application/octet-stream"):
        self.client.put_object(
            self.bucket, key, io.BytesIO(data), length=len(data),
            content_type=content_type,
        )
        return f"minio://{self.bucket}/{key}"

    def get_bytes(self, uri):
        bucket, key = self._parse(uri)
        response = self.client.get_object(bucket, key)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    def exists(self, uri):
        bucket, key = self._parse(uri)
        try:
            self.client.stat_object(bucket, key)
            return True
        except Exception as exc:
            # MinIO's S3 API uses NoSuchKey / NoSuchObject for missing objects.
            code = getattr(getattr(exc, "code", None), "value", None) or getattr(exc, "code", None)
            if code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
                return False
            raise

    def delete(self, uri):
        bucket, key = self._parse(uri)
        self.client.remove_object(bucket, key)

    @staticmethod
    def _parse(uri):
        parsed = urlparse(str(uri))
        if parsed.scheme != "minio" or not parsed.netloc or not parsed.path.lstrip("/"):
            raise ValueError("Invalid MinIO object URI")
        return parsed.netloc, parsed.path.lstrip("/")


@lru_cache(maxsize=1)
def get_object_storage():
    endpoint = os.getenv("MINIO_ENDPOINT", "").strip()
    access_key = os.getenv("MINIO_ACCESS_KEY", "").strip()
    secret_key = os.getenv("MINIO_SECRET_KEY", "").strip()
    if not (endpoint and access_key and secret_key):
        return None
    from minio import Minio
    client_options = {}
    ca_file = os.getenv("MINIO_CA_CERT", "").strip()
    if ca_file:
        import urllib3
        client_options["http_client"] = urllib3.PoolManager(
            cert_reqs="CERT_REQUIRED",
            ca_certs=ca_file,
        )
    client = Minio(
        endpoint,
        access_key=access_key,
        secret_key=secret_key,
        secure=os.getenv("MINIO_SECURE", "false").lower() in {"1", "true", "yes"},
        region=os.getenv("MINIO_REGION", "us-east-1"),
        **client_options,
    )
    bucket = os.getenv("MINIO_BUCKET", "vytron-artifacts")
    return ObjectStorage(client, bucket)


def put_report_object(key, data, content_type):
    storage = get_object_storage()
    return storage.put_bytes(key, data, content_type) if storage else None


def get_object_bytes(uri):
    storage = get_object_storage()
    if storage is None:
        raise RuntimeError("MinIO object storage is not configured")
    return storage.get_bytes(uri)


def object_exists(uri):
    storage = get_object_storage()
    return bool(storage and storage.exists(uri))


def delete_object(uri):
    storage = get_object_storage()
    if storage is None:
        raise RuntimeError("MinIO object storage is not configured")
    storage.delete(uri)
