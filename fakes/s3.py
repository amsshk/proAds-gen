"""Fake S3/R2. Writes to a local directory. No network, no credentials.

Mirrors the three boto3 calls activities.store_output makes: head_object,
upload_file, and construction. Scriptable failures let the retry path be
exercised: fail_uploads=2 means the first two upload_file calls raise and
the third succeeds.
"""
import os
import shutil
import threading


class FakeS3Error(Exception):
    pass


class FakeS3Client:
    def __init__(self, root: str, fail_uploads: int = 0, fail_heads: int = 0):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.fail_uploads = fail_uploads
        self.fail_heads = fail_heads
        self.upload_calls = 0
        self.head_calls = 0
        self._lock = threading.Lock()

    def _path(self, bucket: str, key: str) -> str:
        return os.path.join(self.root, bucket, key)

    def head_object(self, Bucket: str, Key: str):
        with self._lock:
            self.head_calls += 1
            if self.head_calls <= self.fail_heads:
                raise FakeS3Error("head failed (scripted)")
        path = self._path(Bucket, Key)
        if not os.path.exists(path):
            # boto3 raises ClientError 404 here; store_output only cares
            # that something was raised.
            raise FakeS3Error("404 not found")
        return {"ContentLength": os.path.getsize(path)}

    def upload_file(self, Filename: str, Bucket: str, Key: str, ExtraArgs=None):
        with self._lock:
            self.upload_calls += 1
            n = self.upload_calls
        if n <= self.fail_uploads:
            raise FakeS3Error(f"upload failed (scripted attempt {n})")
        dest = self._path(Bucket, Key)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(Filename, dest)
        return None

    # Inspection helpers for tests.
    def objects(self, bucket: str) -> list[str]:
        base = os.path.join(self.root, bucket)
        out = []
        for dirpath, _dirs, files in os.walk(base):
            for f in files:
                out.append(os.path.relpath(os.path.join(dirpath, f), base))
        return sorted(out)


_singleton: FakeS3Client | None = None


def client() -> FakeS3Client:
    """One fake client per process, so call counts survive across activities."""
    global _singleton
    if _singleton is None:
        _singleton = FakeS3Client(
            root=os.environ.get("FAKE_S3_ROOT", "/tmp/fake-r2"),
            fail_uploads=int(os.environ.get("FAKE_S3_FAIL_UPLOADS", "0")),
            fail_heads=int(os.environ.get("FAKE_S3_FAIL_HEADS", "0")),
        )
    return _singleton


def reset() -> None:
    global _singleton
    _singleton = None
