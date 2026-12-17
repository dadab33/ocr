import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from ocrdesk.app import create_server
from ocrdesk.core import classify


class LocalServerTests(unittest.TestCase):
    def test_ai_setup_endpoint_starts_background_task_and_reports_status(self):
        class FakeTesseract:
            available = True
            error = ""

        class FakeVision:
            available = True
            vision_available = False
            server_running = False
            engine_name = "Tesseract"
            vision_message = "Modèle vision optionnel absent."
            error = ""

            def install_and_start(self, progress_callback):
                progress_callback(0.5, "Téléchargement test")
                self.vision_available = True
                self.server_running = True

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as temporary:
            vision = FakeVision()
            with (
                patch("ocrdesk.app.LocalTesseract", return_value=FakeTesseract()),
                patch("ocrdesk.app.LocalVisionOCR", return_value=vision),
            ):
                server = create_server(data_dir=Path(temporary))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    request = Request(base + "/api/ai/setup", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                    with urlopen(request, timeout=3) as response:
                        self.assertEqual(response.status, 202)
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        with urlopen(base + "/api/ai/status", timeout=3) as response:
                            status = json.loads(response.read())
                        if not status["busy"]:
                            break
                        time.sleep(0.01)
                    self.assertFalse(status["busy"])
                    self.assertTrue(status["installed"])
                    self.assertTrue(status["running"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)

    def test_local_ui_and_text_processing_api(self):
        with tempfile.TemporaryDirectory() as temporary:
            server = create_server(data_dir=Path(temporary))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stopped = False
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/", timeout=3) as response:
                    page = response.read()
                    self.assertIn(b"OCR Local", page)
                    self.assertIn(b"ai-setup", page)
                with urlopen(base + "/api/ai/status", timeout=3) as response:
                    ai_status = json.loads(response.read())
                self.assertFalse(ai_status["busy"])
                self.assertEqual(ai_status["total_bytes"], 1579909770)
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

    def test_vision_can_classify_cni_from_image_when_ocr_text_is_unmatched(self):
        class FakeTesseract:
            available = True
            error = ""

        class FakeVision:
            available = True
            vision_available = True
            vision_operational = True
            vision_message = ""
            last_engine = ""

            def __init__(self):
                self.structured_extraction_called = False

            def reset_request(self):
                pass

            def classify_and_extract_fields(self, _images, _ocr_text, _doc_types):
                self.structured_extraction_called = True
                return {"document_type_id": "carte-identite-fr", "fields": {"sexe": "F"}}

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as temporary:
            vision = FakeVision()
            with (
                patch("ocrdesk.app.LocalTesseract", return_value=FakeTesseract()),
                patch("ocrdesk.app.LocalVisionOCR", return_value=vision),
                patch("ocrdesk.app.extract_document", return_value=("Texte OCR incomplet", "OCR local")),
                patch("ocrdesk.app.render_document_pages", return_value=[b"synthetic image"]),
            ):
                server = create_server(data_dir=Path(temporary))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    boundary = "----OCRLocalVisionFallbackTest"
                    body = (
                        f"--{boundary}\r\n"
                        'Content-Disposition: form-data; name="file"; filename="cni-test.png"\r\n'
                        "Content-Type: image/png\r\n\r\n"
                    ).encode() + b"synthetic image" + f"\r\n--{boundary}--\r\n".encode()
                    request = Request(
                        base + "/api/process",
                        data=body,
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                        method="POST",
                    )
                    with urlopen(request, timeout=5) as response:
                        result = json.loads(response.read())
                    self.assertEqual(result["classification"]["category_id"], "carte-identite-fr")
                    self.assertTrue(vision.structured_extraction_called)
                    self.assertEqual(result["fields"]["sexe"]["value"], "F")
                    self.assertEqual(result["fields"]["sexe"]["source"], "vision_ai")
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)

    def test_vision_matches_invoice_type_and_fields_semantically(self):
        class FakeTesseract:
            available = True
            error = ""

        class FakeVision:
            available = True
            vision_available = True
            vision_operational = True
            vision_message = ""
            last_engine = ""

            def reset_request(self):
                pass

            def classify_and_extract_fields(self, _images, ocr_text, doc_types):
                self.ocr_text = ocr_text
                self.doc_types = doc_types
                return {
                    "document_type_id": "facture",
                    "fields": {"numero_de_la_facture": "0115126036378", "montant_ttc": "126.30 EUR"},
                }

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as temporary:
            vision = FakeVision()
            invoice_type = {
                "id": "facture",
                "name": "Pièce comptable",
                "description": "Facture fournisseur",
                "keywords": ["Facture montant TTC et fournitures commandés"],
                "threshold": 0.22,
                "fields": [
                    {"id": "numero_de_la_facture", "name": "Numéro de la facture", "strategy": "label", "aliases": []},
                    {"id": "liste_matos", "name": "Liste du matériel acheté", "strategy": "label", "aliases": []},
                    {"id": "montant_ttc", "name": "Montant TTC", "strategy": "label", "aliases": []},
                ],
            }
            ocr_text = "FACTURE N° 0115126036378\nMONTANT TTC 126.30 EUR\nCOMMANDE FOURNITURES"
            self.assertIsNone(classify(ocr_text, [invoice_type], []) ["category_id"])

            with (
                patch("ocrdesk.app.LocalTesseract", return_value=FakeTesseract()),
                patch("ocrdesk.app.LocalVisionOCR", return_value=vision),
                patch("ocrdesk.app.extract_document", return_value=(ocr_text, "Image OCR")),
                patch("ocrdesk.app.render_document_pages", return_value=[b"synthetic invoice image"]),
            ):
                server = create_server(data_dir=Path(temporary))
                server.repository.save_type(invoice_type)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    boundary = "----OCRLocalInvoiceVisionTest"
                    body = (
                        f"--{boundary}\r\n"
                        'Content-Disposition: form-data; name="file"; filename="facture-test.png"\r\n'
                        "Content-Type: image/png\r\n\r\n"
                    ).encode() + b"synthetic invoice image" + f"\r\n--{boundary}--\r\n".encode()
                    request = Request(
                        base + "/api/process",
                        data=body,
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                        method="POST",
                    )
                    with urlopen(request, timeout=5) as response:
                        result = json.loads(response.read())
                    self.assertEqual(result["classification"]["category_id"], "facture")
                    self.assertEqual(result["fields"]["montant_ttc"]["value"], "126.30 EUR")
                    self.assertEqual(result["fields"]["montant_ttc"]["source"], "vision_ai")
                    self.assertIn("Facture montant TTC", vision.doc_types[-1]["keywords"][0])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
