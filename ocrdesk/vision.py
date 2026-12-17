"""Optional offline Qwen3-VL sidecar powered by a portable llama.cpp server."""

from __future__ import annotations

import base64
from collections import deque
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MODEL_NAME = "Qwen3-VL-2B-Instruct"
MODEL_FILE = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
PROJECTOR_FILE = "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
CNI_JSON_KEYS = {
    "nom": "last_name",
    "prenoms": "first_names",
    "date_naissance": "date_of_birth",
    "lieu_naissance": "place_of_birth",
    "nationalite": "nationality",
    "sexe": "sex",
    "numero_document": "document_number",
    "date_expiration": "expiration_date",
}


def application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


class LocalVisionOCR:
    """Use local Qwen3-VL for structured extraction, with Tesseract as the fast path."""

    def __init__(self, fallback):
        self.fallback = fallback
        configured_dir = os.environ.get("OCR_LOCAL_AI_DIR")
        self.ai_dir = Path(configured_dir).expanduser().resolve() if configured_dir else application_dir() / "ai"
        self.model_dir = self.ai_dir / "models" / "qwen3vl-2b"
        self.model_path = self.model_dir / MODEL_FILE
        self.projector_path = self.model_dir / PROJECTOR_FILE
        self.server_path = self.ai_dir / "llama" / "runtime" / ("llama-server.exe" if os.name == "nt" else "llama-server")
        self._process: subprocess.Popen | None = None
        self._port: int | None = None
        self._server_lock = threading.Lock()
        self._request_lock = threading.Lock()
        self._request_state = threading.local()
        self._vision_error = ""
        self._server_stderr: deque[str] = deque(maxlen=80)
        self._server_stderr_reader: threading.Thread | None = None

    def _capture_server_stderr(self, stream) -> None:
        try:
            for line in iter(stream.readline, b""):
                self._server_stderr.append(line.decode("utf-8", errors="replace").rstrip())
        except OSError:
            pass

    @property
    def vision_available(self) -> bool:
        return self.server_path.is_file() and self.model_path.is_file() and self.projector_path.is_file()

    @property
    def available(self) -> bool:
        return self.vision_available or self.fallback.available

    @property
    def engine_name(self) -> str:
        if self.vision_available:
            if self._vision_error and self.fallback.available:
                return "Tesseract (secours; IA indisponible)"
            return f"IA locale {MODEL_NAME}"
        return "Tesseract" if self.fallback.available else "indisponible"

    @property
    def vision_operational(self) -> bool:
        return self.vision_available and not self._vision_error

    @property
    def last_engine(self) -> str:
        return getattr(self._request_state, "engine", "")

    @property
    def vision_used(self) -> bool:
        return bool(getattr(self._request_state, "vision_used", False))

    def reset_request(self) -> None:
        self._request_state.engine = ""
        self._request_state.vision_used = False
        self._vision_error = ""

    @property
    def error(self) -> str:
        if self.available:
            return ""
        return self.fallback.error or "Aucun moteur OCR local n’est disponible."

    @property
    def vision_message(self) -> str:
        if self.vision_available:
            return self._vision_error
        return "Modèle vision optionnel absent; Tesseract local sera utilisé." if self.fallback.available else ""

    def _start_server(self) -> str:
        if self._process and self._process.poll() is None and self._port is not None:
            return f"http://127.0.0.1:{self._port}"
        if not self.vision_available:
            raise RuntimeError("Le modèle Qwen3-VL local ou son moteur llama-server est absent.")

        with self._server_lock:
            if self._process and self._process.poll() is None and self._port is not None:
                return f"http://127.0.0.1:{self._port}"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]

            threads = max(2, min(os.cpu_count() or 4, 8))
            self._server_stderr.clear()
            command = [
                str(self.server_path),
                "--model", str(self.model_path),
                "--mmproj", str(self.projector_path),
                "--alias", MODEL_NAME,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--ctx-size", "8192",
                "--threads", str(threads),
                "--n-gpu-layers", "0",
                "--parallel", "1",
                "--jinja",
            ]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            environment = os.environ.copy()
            bundle_dir = getattr(sys, "_MEIPASS", None)
            if bundle_dir:
                normalized_bundle_dir = os.path.normcase(os.path.abspath(bundle_dir))
                path_entries = [
                    entry for entry in environment.get("PATH", "").split(os.pathsep)
                    if not entry or os.path.normcase(os.path.abspath(entry.strip('"'))) != normalized_bundle_dir
                ]
                environment["PATH"] = os.pathsep.join([str(self.server_path.parent), *path_entries])
            set_dll_directory = None
            if os.name == "nt" and getattr(sys, "frozen", False) and bundle_dir:
                import ctypes

                set_dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
                set_dll_directory.argtypes = [ctypes.c_wchar_p]
                set_dll_directory.restype = ctypes.c_bool
            try:
                if set_dll_directory:
                    # PyInstaller's DLL directory is inherited by child processes;
                    # llama.cpp must load its own/system MSVC runtime, not the
                    # older runtime bundled for Python extensions in _MEIPASS.
                    set_dll_directory(None)
                try:
                    self._process = subprocess.Popen(
                        command,
                        cwd=str(self.server_path.parent),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        creationflags=creationflags,
                        env=environment,
                    )
                finally:
                    if set_dll_directory:
                        set_dll_directory(str(bundle_dir))
            except OSError as error:
                raise RuntimeError("Impossible de lancer le serveur vision local.") from error
            self._server_stderr_reader = threading.Thread(
                target=self._capture_server_stderr,
                args=(self._process.stderr,),
                name="ocr-vision-server-log",
                daemon=True,
            )
            self._server_stderr_reader.start()
            self._port = port
            base_url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                if self._process.poll() is not None:
                    exit_code = self._process.returncode
                    if self._server_stderr_reader:
                        self._server_stderr_reader.join(timeout=1)
                    diagnostic = "\n".join(self._server_stderr).strip()[-3000:]
                    self._process = None
                    self._port = None
                    detail = f" Détails : {diagnostic}" if diagnostic else ""
                    raise RuntimeError(
                        f"Le serveur vision local s’est arrêté au démarrage (code {exit_code}).{detail}"
                    )
                for endpoint in ("/health", "/v1/models"):
                    try:
                        with urlopen(base_url + endpoint, timeout=1) as response:
                            if response.status < 500:
                                return base_url
                    except (OSError, URLError, TimeoutError):
                        pass
                time.sleep(0.5)
            if self._process and self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=3)
            self._process = None
            self._port = None
            raise RuntimeError("Le serveur vision local n’a pas démarré dans le délai prévu.")

    @staticmethod
    def _as_png(image: bytes, orientation_helper=None) -> bytes:
        if orientation_helper:
            image = orientation_helper(image)
        try:
            import pymupdf

            document = pymupdf.open(stream=image)
            page = document[0]
            max_dimension = max(page.rect.width, page.rect.height)
            scale = min(1.0, 1400 / max_dimension) if max_dimension else 1.0
            return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")
        except Exception as error:
            raise RuntimeError("L’image ne peut pas être préparée pour le modèle vision local.") from error

    def _complete(self, images: list[bytes], prompt: str, max_tokens: int = 512, json_mode: bool = False) -> str:
        base_url = self._start_server()
        content = []
        for image in images:
            png = self._as_png(image, getattr(self.fallback, "_correct_orientation", None))
            encoded = base64.b64encode(png).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
        content.append({"type": "text", "text": prompt})
        payload_value = {
            "model": MODEL_NAME,
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if json_mode:
            payload_value["response_format"] = {"type": "json_object"}
        payload = json.dumps(payload_value).encode("utf-8")
        request = Request(
            base_url + "/v1/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._request_lock:
            try:
                with urlopen(request, timeout=180) as response:
                    result = json.loads(response.read().decode("utf-8"))
            except HTTPError as error:
                raise RuntimeError(f"Le serveur vision local a répondu HTTP {error.code}.") from error
            except (TimeoutError, socket.timeout) as error:
                raise RuntimeError("Délai dépassé (180 s) pendant l’inférence Qwen3-VL locale.") from error
            except URLError as error:
                if isinstance(error.reason, (TimeoutError, socket.timeout)):
                    raise RuntimeError("Délai dépassé (180 s) pendant l’inférence Qwen3-VL locale.") from error
                raise RuntimeError("Connexion au serveur vision local interrompue.") from error
            except (OSError, json.JSONDecodeError) as error:
                raise RuntimeError("Échec de l’inférence Qwen3-VL locale.") from error
        try:
            message = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise RuntimeError("Réponse invalide du modèle vision local.") from error
        if isinstance(message, list):
            message = "\n".join(str(item.get("text", "")) for item in message if isinstance(item, dict))
        return str(message).strip()

    def __call__(self, image: bytes) -> str:
        if self.fallback.available:
            try:
                self._request_state.engine = "Tesseract local"
                result = self.fallback(image)
                self._vision_error = ""
                return result
            except RuntimeError as error:
                self._vision_error = str(error)
                if not self.vision_available:
                    raise
        if self.vision_available:
            return self.recognize_with_vision(image)
        raise RuntimeError(self.error)

    def recognize_with_vision(self, image: bytes) -> str:
        """Use the VLM as a slower OCR retry, only when deterministic OCR is incomplete."""
        return self.recognize_pages_with_vision([image])

    def recognize_pages_with_vision(self, images: list[bytes]) -> str:
        """Transcribe up to two related pages with the local vision model."""
        if not self.vision_available:
            raise RuntimeError("Le modèle Qwen3-VL local n’est pas présent à côté de l’EXE.")
        result = self._complete(
            images[:2],
            "Transcribe all visible text exactly. Preserve the document's wording and do not infer missing content.",
            max_tokens=2048,
        )
        if not result:
            self._vision_error = "Le modèle n’a renvoyé aucun texte."
            raise RuntimeError(self._vision_error)
        self._vision_error = ""
        self._request_state.engine = "Qwen3-VL local"
        self._request_state.vision_used = True
        return result

    def extract_fields(self, images: list[bytes], doc_type: dict, fields: list[dict] | None = None) -> dict[str, str]:
        """Ask Qwen3-VL for direct structured extraction using an explicit JSON schema."""
        if not self.vision_available or not images:
            return {}
        fields = fields if fields is not None else doc_type.get("fields", [])
        if not fields:
            return {}
        output_keys = {
            str(field.get("id", "")): (
                CNI_JSON_KEYS.get(str(field.get("id", "")), str(field.get("id", "")))
                if doc_type.get("id") == "carte-identite-fr"
                else str(field.get("id", ""))
            )
            for field in fields if field.get("id")
        }
        schema = {output_keys[field_id]: None for field_id in output_keys}
        descriptions = [
            {
                "json_key": output_keys.get(str(field.get("id", "")), str(field.get("id", ""))),
                "nom": field.get("name", ""),
                "libelles": field.get("aliases", []),
            }
            for field in fields
        ]
        identity_name_rule = (
            " For a French identity card, put only the value associated with NOM DE FAMILLE, FAMILY NAME, "
            "or SURNAME in last_name. Put every given name associated with PRENOMS or GIVEN NAMES in "
            "first_names. Never move a given name into last_name or split the given names between keys."
            if doc_type.get("id") == "carte-identite-fr" and {"nom", "prenoms"}.issubset(output_keys)
            else ""
        )
        prompt = (
            "Inspect every provided page of this document. Extract only values that are visibly printed; "
            "never guess, infer, or copy a field label as its value. Preserve names and dates as printed. "
            "For missing or unreadable values use null. Return only one valid JSON object, with exactly "
            "the keys in the schema and no extra text."
            f"{identity_name_rule} "
            f"Document type: {doc_type.get('name', 'document')}. "
            f"Requested fields and label hints: {json.dumps(descriptions, ensure_ascii=False)}. "
            f"JSON schema: {json.dumps(schema, ensure_ascii=False)}"
        )
        result = self._complete(images[:2], prompt, max_tokens=512, json_mode=True)
        start, end = result.find("{"), result.rfind("}")
        if start < 0 or end < start:
            return {}
        try:
            parsed = json.loads(result[start:end + 1])
        except json.JSONDecodeError:
            return {}
        if not isinstance(parsed, dict):
            return {}
        output_to_id = {output_key: field_id for field_id, output_key in output_keys.items()}
        values: dict[str, str] = {}
        for key, value in parsed.items():
            field_id = output_to_id.get(key, key if key in output_keys else None)
            if field_id is None:
                continue
            if isinstance(value, list):
                value = ", ".join(str(part) for part in value)
            if not isinstance(value, str):
                continue
            value = " ".join(value.split()).strip()
            if value and value.casefold() not in {"null", "unknown", "not found", "n/a"}:
                values[field_id] = value[:300]
        self._request_state.engine = "Qwen3-VL local"
        self._request_state.vision_used = True
        self._vision_error = ""
        return values

    def classify_and_extract_fields(
        self,
        images: list[bytes],
        ocr_text: str,
        doc_types: list[dict],
    ) -> dict[str, object]:
        """Classify an image against user-defined types and map their fields semantically."""
        if not self.vision_available or not images or not doc_types:
            return {}

        type_hints = [
            {
                "id": doc_type.get("id", ""),
                "name": doc_type.get("name", ""),
                "description": doc_type.get("description", ""),
                "keywords": doc_type.get("keywords", []),
                "fields": [
                    {
                        "id": field.get("id", ""),
                        "name": field.get("name", ""),
                        "aliases": field.get("aliases", []),
                    }
                    for field in doc_type.get("fields", [])
                ],
            }
            for doc_type in doc_types
        ]
        prompt = (
            "Analyse l’image et identifie le type de document le plus adapté parmi les types configurés. "
            "Décide par le sens et le contexte, pas par égalité littérale avec un mot-clé : la casse, les accents, "
            "les abréviations et les formulations proches peuvent varier. Pour les champs, associe le libellé visible "
            "à la définition du champ même si les mots diffèrent légèrement (par exemple « Total TTC » correspond "
            "à « Montant TTC »). Utilise le texte OCR local ci-dessous comme indice, en vérifiant les valeurs sur "
            "l’image. Ne devine jamais. Si aucun type ne correspond, renvoie null et un objet fields vide. "
            "Pour un champ de liste, résume les éléments visibles en une chaîne concise séparée par des points-virgules. "
            "N’utilise que les identifiants des champs du type choisi. Retourne les valeurs comme chaînes ou null, "
            "sans commentaire ni transcription complète. "
            f"Types et champs configurés : {json.dumps(type_hints, ensure_ascii=False)}. "
            f"Texte OCR local (peut contenir des erreurs) : {str(ocr_text or '')[:8000]}. "
            'Format JSON attendu : {"document_type_id": "identifiant ou null", "fields": {"identifiant_champ": "valeur ou null"}}'
        )
        response = self._complete(images[:2], prompt, max_tokens=384, json_mode=True)
        start, end = response.find("{"), response.rfind("}")
        if start < 0 or end < start:
            return {}
        try:
            parsed = json.loads(response[start:end + 1])
        except json.JSONDecodeError:
            return {}
        if not isinstance(parsed, dict):
            return {}

        type_id = parsed.get("document_type_id")
        doc_type = next((item for item in doc_types if item.get("id") == type_id), None)
        if not doc_type:
            return {"document_type_id": None, "fields": {}}

        configured_fields = {str(field.get("id")): field for field in doc_type.get("fields", []) if field.get("id")}
        raw_fields = parsed.get("fields")
        values: dict[str, str] = {}
        if isinstance(raw_fields, dict):
            for field_id, raw_value in raw_fields.items():
                if field_id not in configured_fields or raw_value is None:
                    continue
                if isinstance(raw_value, dict):
                    raw_value = "; ".join(str(value) for value in raw_value.values() if value is not None)
                elif isinstance(raw_value, list):
                    parts = []
                    for part in raw_value:
                        if isinstance(part, dict):
                            parts.append(" ".join(str(value) for value in part.values() if value is not None))
                        elif part is not None:
                            parts.append(str(part))
                    raw_value = "; ".join(parts)
                elif not isinstance(raw_value, str):
                    raw_value = str(raw_value) if isinstance(raw_value, (int, float)) else ""
                value = " ".join(raw_value.split()).strip()[:300]
                if value and value.casefold() not in {"null", "unknown", "not found", "n/a"}:
                    values[field_id] = value

        self._request_state.engine = "Qwen3-VL local"
        self._request_state.vision_used = True
        self._vision_error = ""
        return {"document_type_id": str(type_id), "fields": values}

    def close(self) -> None:
        with self._server_lock:
            process = self._process
            self._process = None
            self._port = None
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
