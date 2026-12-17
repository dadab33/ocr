import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from ocrdesk.app import create_server


class LocalServerTests(unittest.TestCase):
    def test_local_ui_and_text_processing_api(self):
        with tempfile.TemporaryDirectory() as temporary:
            server = create_server(data_dir=Path(temporary))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stopped = False
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/", timeout=3) as response:
                    self.assertIn(b"OCR Local", response.read())
                with urlopen(base + "/api/types", timeout=3) as response:
                    types = json.loads(response.read())
                self.assertEqual(types[0]["id"], "carte-identite-fr")

                boundary = "----OCRLocalTestBoundary"
                file_text = b"REPUBLIQUE FRANCAISE\nCARTE NATIONALE D'IDENTITE\nNOM\nDUPONT\nPRENOMS\nALICE"
                body = (
                    f"--{boundary}\r\n"
                    'Content-Disposition: form-data; name="file"; filename="id.txt"\r\n'
                    "Content-Type: text/plain; charset=utf-8\r\n\r\n"
                ).encode() + file_text + f"\r\n--{boundary}--\r\n".encode()
                request = Request(
                    base + "/api/process",
                    data=body,
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                    method="POST",
                )
                with urlopen(request, timeout=5) as response:
                    result = json.loads(response.read())
                self.assertEqual(result["classification"]["category_id"], "carte-identite-fr")
                self.assertEqual(result["fields"]["nom"]["value"], "DUPONT")
                shutdown_request = Request(base + "/api/shutdown", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(shutdown_request, timeout=3) as response:
                    self.assertEqual(json.loads(response.read()), {"ok": True})
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
                stopped = True
            finally:
                if not stopped:
                    server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
