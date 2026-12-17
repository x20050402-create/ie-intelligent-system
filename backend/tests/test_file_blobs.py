import hashlib
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.modules.files.blobs import MAX_UPLOAD_BYTES, UploadTooLarge, blob_path, store_blob


class BlobStorageTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file_id = uuid4()

    def test_exact_limit_hash_and_exclusive_path(self):
        content = b"x" * MAX_UPLOAD_BYTES
        version_id = uuid4()
        blob = store_blob(self.root, self.file_id, version_id, BytesIO(content))
        self.assertEqual(blob.path, f"{self.file_id}/{version_id}.bin")
        self.assertEqual(blob.size, 52_428_800)
        self.assertEqual(blob.sha256, hashlib.sha256(content).hexdigest())
        path = blob_path(self.root, self.file_id, blob.path)
        with self.assertRaises(FileExistsError):
            store_blob(self.root, self.file_id, version_id, BytesIO(b"overwrite"))
        self.assertEqual(path.read_bytes(), content)

    def test_one_byte_over_limit_removes_partial_blob(self):
        with self.assertRaises(UploadTooLarge):
            store_blob(self.root, self.file_id, uuid4(), BytesIO(b"x" * (MAX_UPLOAD_BYTES + 1)))
        self.assertEqual(list(self.root.rglob("*.bin")), [])

    def test_storage_path_is_scoped_to_own_file(self):
        for name in (f"{uuid4()}/{uuid4()}.bin", f"{self.file_id}/other.bin", f"../{uuid4()}.bin"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                blob_path(self.root, self.file_id, name)
