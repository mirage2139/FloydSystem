import hashlib
from pathlib import Path
import tempfile
import unittest
from floyd_next.font_inventory import variants,checksums


class FontInventoryTest(unittest.TestCase):
    def test_exact_legacy_matrix(self):
        rows=list(variants())
        self.assertEqual(len(rows),504)
        self.assertEqual(len({r['filename'] for r in rows}),504)
        self.assertIn('Material_Symbols_Outlined-20-100-1_-25.ttf',[r['filename'] for r in rows])

    def test_hashes_only_local_files(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'synthetic.ttf').write_bytes(b"fixture")
            (root/'metadata.txt').write_text("not a font")
            self.assertEqual(checksums(root),{"synthetic.ttf":hashlib.sha256(b"fixture").hexdigest()})
