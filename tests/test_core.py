import json
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ocrdesk.core import (
    LocalRepository,
    classify,
    default_types,
    extract_fields,
    validate_types,
)
from ocrdesk.formats import extract_document


class CoreTests(unittest.TestCase):
    def test_ai_asset_download_is_verified_before_installing(self):
        from ocrdesk.vision import LocalVisionOCR

        contents = b"verified local model test"
        response = io.BytesIO(contents)
        response.status = 200
        response.headers = {}
        response.getcode = lambda: 200
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "model.gguf"
            progress = []
            with patch("ocrdesk.vision.urlopen", return_value=response):
                LocalVisionOCR._download_verified_file(
                    "https://example.test/model.gguf",
                    target,
                    len(contents),
                    hashlib.sha256(contents).hexdigest().upper(),
                    lambda current, total: progress.append((current, total)),
                )
            self.assertEqual(target.read_bytes(), contents)
            self.assertEqual(progress[-1], (len(contents), len(contents)))
            self.assertFalse(target.with_name("model.gguf.part").exists())

    def test_identity_card_is_detected_from_french_terms(self):
        result = classify("RÉPUBLIQUE FRANÇAISE\nCARTE NATIONALE D'IDENTITÉ", default_types(), [])
        self.assertEqual(result["category_id"], "carte-identite-fr")
        self.assertGreaterEqual(result["confidence"], 0.22)

    def test_type_name_and_word_order_are_used_even_without_configured_keywords(self):
        birth = {"id": "acte-de-naissance", "name": "Acte de naissance", "keywords": [], "exclude_keywords": [], "threshold": 0.22, "fields": []}
        text = "COMMUNE DE BORDEAUX\nCOPIE INTEGRALE D'ACTE DE NAISSANCE\nNé le 4 mai 1990 à Bordeaux"
        self.assertEqual(classify(text, default_types() + [birth], [])["category_id"], "acte-de-naissance")
        sentence = {"id": "acte", "name": "Acte", "keywords": ["naissance de l'enfant acte"], "exclude_keywords": [], "threshold": 0.22, "fields": []}
        self.assertEqual(classify(text, [sentence], [])["category_id"], "acte")

    def test_unknown_document_is_not_forced_into_a_type(self):
        result = classify("Menu du jour\nSoupe et café", default_types(), [])
        self.assertIsNone(result["category_id"])
        self.assertEqual(result["name"], "À vérifier")

    def test_learned_examples_can_improve_type_similarity(self):
        types = [{"id": "attestation", "name": "Attestation", "keywords": [], "exclude_keywords": [], "threshold": 0.2, "fields": []}]
        examples = [{"category_id": "attestation", "text": "CERTIFICAT DE RESIDENCE\nNom du bénéficiaire: MARTIN"}]
        result = classify("CERTIFICAT DE RESIDENCE\nNom du bénéficiaire: DURAND", types, examples)
        self.assertEqual(result["category_id"], "attestation")

    def test_label_extraction_does_not_confuse_nom_with_prenoms(self):
        doc_type = {
            "id": "id-fr",
            "fields": [
                {"id": "nom", "name": "Nom", "strategy": "label", "aliases": ["NOM"]},
                {"id": "prenoms", "name": "Prénoms", "strategy": "label", "aliases": ["PRÉNOMS"]},
                {"id": "naissance", "name": "Date de naissance", "strategy": "date", "aliases": ["DATE DE NAISSANCE"], "normalizer": "date_iso"},
            ],
        }
        fields = extract_fields("NOM\nDUPONT\nPRÉNOMS\nALICE MARIE\nDATE DE NAISSANCE : 04/05/1990", doc_type, [])
        self.assertEqual(fields["nom"]["value"], "DUPONT")
        self.assertEqual(fields["prenoms"]["value"], "ALICE MARIE")
        self.assertEqual(fields["naissance"]["value"], "1990-05-04")

    def test_identity_card_extracts_values_from_bilingual_labels(self):
        text = """REPUBLIQUE FRANCAISE
1. NOM/SUMAME
DUPONT
2. PRENOMS/GIVEN NAMES
ALICE MARIE
3. SEXE/SEX NATIONALITE/NATIONALITY DATE DE NAISS./DATE OF BIRTH
F FRA 04 05 1990
4b. LIEU DE NAISSANCE/PLACE OF BIRTH
PARIS
5. DOCUMENT/DOCUMENT NO DATE D'EXPIRY/EXPIRY DATE
AB123456 04 05 2030"""
        doc_type = next(item for item in default_types() if item["id"] == "carte-identite-fr")

        fields = extract_fields(text, doc_type, [])

        self.assertEqual(fields["nom"]["value"], "DUPONT")
        self.assertEqual(fields["prenoms"]["value"], "ALICE MARIE")
        self.assertEqual(fields["date_naissance"]["value"], "04/05/1990")
        self.assertEqual(fields["lieu_naissance"]["value"], "PARIS")
        self.assertEqual(fields["sexe"]["value"], "F")
        self.assertEqual(fields["nationalite"]["value"], "FRA")
        self.assertEqual(fields["date_expiration"]["value"], "04/05/2030")
        self.assertEqual(fields["numero_document"]["value"], "AB123456")

    def test_existing_identity_card_aliases_skip_bilingual_family_name_label(self):
        doc_type = {
            "id": "carte-identite-fr",
            "fields": [{"id": "nom", "name": "Nom", "aliases": ["NOM", "SURNAME"]}],
        }

        fields = extract_fields("NOM DE FAMILLE/SURNAME\nDUPONT", doc_type, [])

        self.assertEqual(fields["nom"]["value"], "DUPONT")

    def test_identity_card_uses_checked_mrz_dates_when_front_label_is_missed(self):
        def check_digit(value):
            values = [int(char) for char in value]
            return str(sum(number * weight for number, weight in zip(values, [7, 3, 1] * 3)) % 10)

        birth = "900504"
        expiry = "300504"
        mrz_line = (
            birth + check_digit(birth) + "F"
            + expiry + check_digit(expiry) + "FRA" + "<" * 11 + "0"
        )
        text = f"CARTE NATIONALE D'IDENTITE\n{mrz_line}"
        doc_type = next(item for item in default_types() if item["id"] == "carte-identite-fr")

        fields = extract_fields(text, doc_type, [])

        self.assertEqual(fields["date_naissance"]["value"], "04/05/1990")
        self.assertEqual(fields["date_expiration"]["value"], "04/05/2030")
        self.assertEqual(fields["sexe"]["value"], "F")
        self.assertEqual(fields["nationalite"]["value"], "FRA")
        self.assertEqual(fields["date_naissance"]["source"], "mrz_checksum")

    def test_vision_keeps_rule_values_on_disagreement_and_fills_missing_fields(self):
        from ocrdesk.app import _merge_vision_suggestions

        fields = {
            "nom": {"value": "NOMTEST", "source": "rules", "confidence": 0.72},
            "prenoms": {"value": "", "source": "", "confidence": 0.0},
            "date_naissance": {"value": "04/05/1990", "source": "mrz_checksum", "confidence": 0.82},
            "sexe": {"value": "F", "source": "rules", "confidence": 0.72},
        }
        configured_fields = [
            {"id": "nom", "name": "Nom", "aliases": ["NOM"]},
            {"id": "prenoms", "name": "Prénoms", "aliases": ["PRENOMS"]},
            {"id": "date_naissance", "name": "Date de naissance", "strategy": "date", "aliases": ["DATE DE NAISSANCE"]},
            {"id": "sexe", "name": "Sexe", "aliases": ["SEXE"]},
        ]
        suggestions = {
            "nom": "AUTRETEST",
            "prenoms": "PRENOMTEST",
            "date_naissance": "01/01/2000",
            "sexe": "F",
        }

        applied = _merge_vision_suggestions(fields, configured_fields, suggestions)

        self.assertEqual(applied, 2)
        self.assertEqual(fields["nom"]["value"], "NOMTEST")
        self.assertEqual(fields["nom"]["source"], "rules")
        self.assertEqual(fields["prenoms"]["value"], "PRENOMTEST")
        self.assertEqual(fields["prenoms"]["source"], "vision_ai")
        self.assertEqual(fields["date_naissance"]["value"], "04/05/1990")
        self.assertEqual(fields["date_naissance"]["source"], "mrz_checksum")
        self.assertEqual(fields["sexe"]["source"], "vision_consensus")

    def test_cni_sanitizer_removes_label_spillover_but_keeps_plausible_values(self):
        from ocrdesk.app import _sanitize_cni_rule_fields

        doc_type = next(item for item in default_types() if item["id"] == "carte-identite-fr")
        fields = {
            "nom": {"value": "ID DOC NO", "confidence": 0.72, "source": "rules"},
            "prenoms": {"value": "IDENTITY CARD", "confidence": 0.72, "source": "rules"},
            "date_naissance": {"value": "", "confidence": 0.0, "source": ""},
            "lieu_naissance": {"value": "12 1991 FRA 04 F", "confidence": 0.72, "source": "rules"},
            "nationalite": {"value": "FRA", "confidence": 0.72, "source": "rules"},
            "sexe": {"value": "F", "confidence": 0.72, "source": "rules"},
            "numero_document": {"value": "", "confidence": 0.0, "source": ""},
            "date_expiration": {"value": "", "confidence": 0.0, "source": ""},
        }

        _sanitize_cni_rule_fields(fields, doc_type)

        self.assertEqual(fields["nom"]["value"], "")
        self.assertEqual(fields["prenoms"]["value"], "")
        self.assertEqual(fields["lieu_naissance"]["value"], "")
        self.assertEqual(fields["nationalite"]["value"], "FRA")
        self.assertEqual(fields["sexe"]["value"], "F")

    def test_regex_can_capture_a_custom_field(self):
        doc_type = {"id": "invoice", "fields": [{"id": "invoice_no", "name": "Numéro", "strategy": "regex", "pattern": r"Facture\s*#\s*(?P<value>[A-Z0-9-]+)", "normalizer": "trim"}]}
        self.assertEqual(extract_fields("Facture # AB-123", doc_type, [])["invoice_no"]["value"], "AB-123")

    def test_learned_alias_can_extract_a_field_without_configured_code(self):
        doc_type = {"id": "attestation", "fields": [{"id": "reference", "name": "Référence", "strategy": "label", "aliases": []}]}
        examples = [{"category_id": "attestation", "text": "N° de dossier: ABC123", "fields": {"reference": "ABC123"}}]
        fields = extract_fields("N° de dossier: XYZ987", doc_type, examples)
        self.assertEqual(fields["reference"]["learned_aliases"], ["N° de dossier"])
        self.assertEqual(fields["reference"]["value"], "XYZ987")

    def test_invalid_regular_expression_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Expression régulière invalide"):
            validate_types([{"name": "Facture", "fields": [{"name": "Numéro", "strategy": "regex", "pattern": "("}]}])

    def test_repository_persists_config_and_explicit_examples(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = LocalRepository(Path(temporary))
            self.assertEqual(len(repo.get_types()), 1)
            repo.save_type({"name": "Reçu", "keywords": ["ticket"], "fields": []})
            example = repo.add_example("recu", "TICKET RESTAURANT", {"total": "12,50"}, "scan.txt")
            self.assertEqual(len(repo.get_examples()), 1)
            self.assertEqual(repo.delete_example(example["id"]), [])
            persisted = json.loads((Path(temporary) / "document_types.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted[-1]["id"], "recu")


class FormatTests(unittest.TestCase):
    def test_vision_pdf_render_uses_one_pixel_per_point_for_cpu_inference(self):
        import struct

        try:
            import pymupdf
        except ImportError:
            self.skipTest("PyMuPDF n’est pas installé")
        from ocrdesk.formats import render_document_pages

        document = pymupdf.open()
        document.new_page(width=300, height=400)
        data = document.tobytes()
        document.close()

        images = render_document_pages("scan.pdf", data, max_pages=1)
        dimensions = struct.unpack(">II", images[0][16:24])

        self.assertEqual(dimensions, (300, 400))

    def test_plain_text_extraction(self):
        text, method = extract_document("note.txt", "Bonjour\nLocal".encode(), None)
        self.assertEqual(text, "Bonjour\nLocal")
        self.assertEqual(method, "Texte brut")

    def test_html_script_content_is_ignored(self):
        text, _ = extract_document("page.html", b"<h1>Facture</h1><script>secret()</script><p>Total 10</p>", None)
        self.assertIn("Facture", text)
        self.assertIn("Total 10", text)
        self.assertNotIn("secret", text)

    def test_docx_text_is_extracted_without_office_installation(self):
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="urn:test"><w:p><w:r><w:t>Bonjour facture</w:t></w:r></w:p></w:document>')
        text, method = extract_document("sample.docx", buffer.getvalue(), None)
        self.assertIn("Bonjour facture", text)
        self.assertEqual(method, "Extraction bureautique locale")

    def test_pdf_text_and_scanned_page_path(self):
        try:
            import pymupdf as fitz
        except ImportError:
            self.skipTest("PyMuPDF n’est pas installé")
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "Facture numéro 123")
        text_pdf = document.tobytes()
        document.close()
        text, method = extract_document("facture.pdf", text_pdf, None)
        self.assertIn("Facture numéro 123", text)
        self.assertEqual(method, "PDF")

        blank = fitz.open()
        blank.new_page()
        scanned_pdf = blank.tobytes()
        blank.close()
        scanned_text, _ = extract_document("scan.pdf", scanned_pdf, lambda _image: "Texte OCR local")
        self.assertEqual(scanned_text, "Texte OCR local")

    def test_image_requires_local_ocr_engine(self):
        with self.assertRaisesRegex(RuntimeError, "Tesseract"):
            extract_document("scan.png", b"not-an-image", None)

    def test_bundled_tesseract_can_read_a_local_rendered_page(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("PyMuPDF n’est pas installé")
        from ocrdesk.app import LocalTesseract

        engine = LocalTesseract()
        if not engine.available:
            self.skipTest("Tesseract français n’est pas installé")
        document = pymupdf.open()
        page = document.new_page(width=800, height=300)
        page.insert_text((50, 150), "OCR LOCAL TEST", fontsize=48)
        image = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).tobytes("png")
        document.close()
        recognized = engine(image).upper()
        self.assertIn("OCR", recognized)
        self.assertIn("LOCAL", recognized)

    def test_vision_sidecar_is_optional_and_can_retry_ocr_locally(self):
        from ocrdesk.vision import LocalVisionOCR

        class NoFallback:
            available = False
            error = "OCR indisponible"

            @staticmethod
            def _correct_orientation(image):
                return image

        vision = LocalVisionOCR(NoFallback())
        self.assertFalse(vision.vision_available)
        self.assertFalse(vision.available)
        with tempfile.TemporaryDirectory() as temporary:
            sidecar = Path(temporary)
            vision.model_path = sidecar / "model.gguf"
            vision.projector_path = sidecar / "mmproj.gguf"
            vision.server_path = sidecar / "llama-server.exe"
            for path in (vision.model_path, vision.projector_path, vision.server_path):
                path.touch()
            vision._complete = lambda _images, prompt, max_tokens=2048: "NOM\nDUPONT\nPRENOMS\nALICE"

            text = vision.recognize_with_vision(b"image")

            self.assertEqual(text, "NOM\nDUPONT\nPRENOMS\nALICE")
            self.assertEqual(vision.last_engine, "Qwen3-VL local")

    def test_vision_sidecar_extracts_configured_fields_as_json(self):
        from ocrdesk.vision import LocalVisionOCR

        class NoFallback:
            available = False
            error = "OCR indisponible"

        vision = LocalVisionOCR(NoFallback())
        with tempfile.TemporaryDirectory() as temporary:
            sidecar = Path(temporary)
            vision.model_path = sidecar / "qwen.gguf"
            vision.projector_path = sidecar / "mmproj.gguf"
            vision.server_path = sidecar / "llama-server.exe"
            for path in (vision.model_path, vision.projector_path, vision.server_path):
                path.touch()
            vision._complete = lambda _images, _prompt, max_tokens=512, json_mode=False: '{"last_name":"DUPONT","sex":"F"}'
            doc_type = {
                "id": "carte-identite-fr",
                "name": "Carte d’identité française",
                "fields": [
                    {"id": "nom", "name": "Nom", "aliases": ["NOM"]},
                    {"id": "sexe", "name": "Sexe", "aliases": ["SEXE"]},
                ],
            }

            fields = vision.extract_fields([b"image"], doc_type)

            self.assertEqual(fields, {"nom": "DUPONT", "sexe": "F"})

    def test_vision_classifies_and_maps_fields_by_meaning(self):
        from ocrdesk.vision import LocalVisionOCR

        class NoFallback:
            available = False
            error = "OCR indisponible"

        vision = LocalVisionOCR(NoFallback())
        with tempfile.TemporaryDirectory() as temporary:
            sidecar = Path(temporary)
            vision.model_path = sidecar / "model.gguf"
            vision.projector_path = sidecar / "mmproj.gguf"
            vision.server_path = sidecar / "llama-server.exe"
            for path in (vision.model_path, vision.projector_path, vision.server_path):
                path.touch()
            vision._complete = lambda _images, _prompt, max_tokens=384, json_mode=False: (
                '{"document_type_id":"facture","fields":'
                '{"numero_facture":"0115126036378","montant_ttc":"126.30 EUR","unknown":"ignored"}}'
            )
            doc_type = {
                "id": "facture",
                "name": "Facture",
                "keywords": ["Facture montant TTC et fournitures commandés"],
                "fields": [
                    {"id": "numero_facture", "name": "Numéro de la facture", "aliases": []},
                    {"id": "montant_ttc", "name": "Montant TTC", "aliases": []},
                ],
            }

            result = vision.classify_and_extract_fields(
                [b"image"], "FACTURE N° 0115126036378\nTOTAL TTC 126.30 EUR", [doc_type]
            )

            self.assertEqual(result["document_type_id"], "facture")
            self.assertEqual(result["fields"], {
                "numero_facture": "0115126036378",
                "montant_ttc": "126.30 EUR",
            })

            vision._vision_error = "previous timeout"
            vision.reset_request()
            self.assertTrue(vision.vision_operational)


if __name__ == "__main__":
    unittest.main()
