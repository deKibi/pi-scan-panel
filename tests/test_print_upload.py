# tests/test_print_upload.py

# Standard Libraries
import subprocess
import threading
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# Third-party Libraries
from werkzeug.datastructures import FileStorage

# Custom Modules
from test_templates import panel


class PrintUploadTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="pi-print-upload-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scan_dir = self.root / "scans"
        self.scan_dir.mkdir()
        self.upload_dir = self.root / "uploads"
        settings = patch.multiple(
            panel, SCAN_DIR=self.scan_dir, UPLOAD_DIR=self.upload_dir,
            command_lock=threading.Lock(), last_scan=None, MAX_UPLOAD_MB=1,
        )
        settings.start()
        self.addCleanup(settings.stop)
        config = patch.dict(panel.app.config, {
            "TESTING": True, "MAX_CONTENT_LENGTH": 1024 * 1024,
        })
        config.start()
        self.addCleanup(config.stop)
        commands = patch.object(
            panel.subprocess, "run",
            side_effect=AssertionError("Unexpected external command"),
        )
        self.command = commands.start()
        self.addCleanup(commands.stop)
        self.client = panel.app.test_client()
        with self.client.session_transaction() as session:
            session["logged_in"] = True

    def upload(
        self, filename: str = "document.pdf", content: bytes = b"%PDF-test",
        mime_type: str = "application/pdf",
    ):
        return self.client.post("/print-upload", data={
            "upload": (BytesIO(content), filename, mime_type),
        })

    def assert_no_uploads(self) -> None:
        if self.upload_dir.exists():
            self.assertEqual(list(self.upload_dir.iterdir()), [])
        self.assertEqual(list(self.scan_dir.iterdir()), [])

    def test_supported_files_are_spooled_in_full_then_removed(self) -> None:
        pdf_path = self.root / "multipage.pdf"
        with panel.pdfium.PdfDocument.new() as document:
            for _ in range(2):
                page = document.new_page(595, 842)
                page.close()
            document.save(pdf_path)
        pdf_content = pdf_path.read_bytes()
        image_content = BytesIO()
        with panel.Image.new("RGB", (40, 60), "white") as image:
            image.save(image_content, format="PNG")
        jpeg_content = BytesIO()
        with panel.Image.new("RGB", (40, 60), "white") as image:
            image.save(jpeg_content, format="JPEG")

        for name, content, mime_type in (
            ("Заява.PDF", pdf_content, "application/pdf"),
            ("image.png", image_content.getvalue(), "image/png"),
            ("image.jpg", jpeg_content.getvalue(), "image/jpeg"),
            ("image.jpeg", jpeg_content.getvalue(), "image/pjpeg"),
        ):
            with self.subTest(name=name):
                paths = []

                def spool(command, **kwargs):
                    path = Path(command[-1])
                    paths.append(path)
                    self.assertEqual(path.parent, self.upload_dir)
                    self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(command[:-1], [
                        "lp", "-d", panel.PRINTER_NAME,
                        "-o", "media=A4", "-n", "1",
                    ])
                    self.assertTrue(panel.command_lock.locked())
                    self.assertTrue(kwargs["check"])
                    self.assertEqual(
                        kwargs["timeout"], panel.PRINT_TIMEOUT_SECONDS
                    )
                    return subprocess.CompletedProcess(
                        command, 0, stdout="request id is test-1\n", stderr="",
                    )

                self.command.side_effect = spool
                self.command.reset_mock()
                response = self.upload(name, content, mime_type)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.location, "/")
                self.command.assert_called_once()
                self.assertFalse(paths[0].exists())
                self.assertFalse(panel.command_lock.locked())
                self.assert_no_uploads()
                for _ in range(2):
                    home = self.client.get(response.location)
                    self.assertEqual(home.status_code, 200)
                    if _ == 0:
                        self.assertIn(
                            "Файл відправлено на друк.",
                            home.get_data(as_text=True),
                        )
                self.command.assert_called_once()

    def test_missing_empty_and_unsupported_files_are_not_printed(self) -> None:
        response = self.client.post("/print-upload", data={})
        self.assertIn(
            "Оберіть файл для друку.", response.get_data(as_text=True)
        )
        for filename, content, mime_type, message in (
            ("", b"", "application/pdf", "Оберіть файл для друку."),
            ("empty.pdf", b"", "application/pdf", "Файл порожній."),
            (
                "document.docx", b"Word", "application/octet-stream",
                "Підтримуються тільки",
            ),
            ("image.pdf", b"data", "image/png", "Тип файлу не відповідає"),
            (
                "file.pdf", b"data", "application/octet-stream",
                "Тип файлу не відповідає",
            ),
        ):
            with self.subTest(filename=filename, mime_type=mime_type):
                response = self.upload(filename, content, mime_type)
                self.assertEqual(response.status_code, 200)
                self.assertIn(message, response.get_data(as_text=True))
                self.assert_no_uploads()
        self.command.assert_not_called()

    def test_large_upload_is_rejected(self) -> None:
        body = (
            b'--upload-test\r\nContent-Disposition: form-data; name="upload"; '
            b'filename="large.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
            + b"x" * (1024 * 1024) + b"\r\n--upload-test--\r\n"
        )
        response = self.client.post(
            "/print-upload", data=body,
            content_type="multipart/form-data; boundary=upload-test",
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn(
            "Максимальний розмір: 1 MB", response.get_data(as_text=True)
        )
        self.command.assert_not_called()
        self.assert_no_uploads()

    def test_upload_requires_login(self) -> None:
        with self.client.session_transaction() as session:
            session.clear()
        response = self.upload()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login")
        self.command.assert_not_called()
        self.assert_no_uploads()

    def test_busy_command_does_not_print_and_removes_upload(self) -> None:
        with panel.command_lock:
            response = self.upload()
            self.assertTrue(panel.command_lock.locked())
        self.assertIn(
            "вже виконує іншу команду", response.get_data(as_text=True)
        )
        self.command.assert_not_called()
        self.assert_no_uploads()

    def test_print_errors_release_lock_and_remove_upload(self) -> None:
        for error, message in (
            (subprocess.TimeoutExpired("lp", 60), "перевищила ліміт часу"),
            (
                subprocess.CalledProcessError(
                    1, "lp", output="", stderr="test failure"
                ),
                "Не вдалося відправити файл",
            ),
            (FileNotFoundError("lp"), "Не вдалося запустити команду друку"),
        ):
            with self.subTest(error=type(error).__name__):
                self.command.side_effect = error
                response = self.upload()
                self.assertEqual(response.status_code, 200)
                self.assertIn(message, response.get_data(as_text=True))
                self.assertFalse(panel.command_lock.locked())
                self.assert_no_uploads()

    def test_partial_save_failure_is_reported_and_cleaned_up(self) -> None:
        def fail_save(upload, destination):
            destination.write(b"partial")
            raise OSError("test write failure")

        with patch.object(FileStorage, "save", fail_save):
            response = self.upload()
        self.assertIn(
            "Не вдалося зберегти файл", response.get_data(as_text=True)
        )
        self.command.assert_not_called()
        self.assert_no_uploads()

    def test_upload_directory_failure_is_reported(self) -> None:
        self.upload_dir.write_bytes(b"not a directory")
        response = self.upload()
        self.assertIn(
            "Не вдалося зберегти файл", response.get_data(as_text=True)
        )
        self.command.assert_not_called()

    def test_name_collision_preserves_existing_file(self) -> None:
        self.upload_dir.mkdir()
        existing = self.upload_dir / "existing.pdf"
        existing.write_bytes(b"existing document")
        with patch.object(
            panel, "create_safe_upload_filename", return_value=existing.name
        ):
            response = self.upload()
        self.assertIn(
            "Не вдалося зберегти файл", response.get_data(as_text=True)
        )
        self.assertEqual(existing.read_bytes(), b"existing document")
        self.command.assert_not_called()

    def test_cleanup_failure_preserves_print_success(self) -> None:
        self.command.side_effect = None
        self.command.return_value = subprocess.CompletedProcess(
            ["lp"], 0, stdout="test job", stderr="",
        )
        with (
            patch.object(Path, "unlink", side_effect=OSError("test cleanup")),
            self.assertLogs(panel.app.logger, level="ERROR") as logs,
        ):
            response = self.upload()
        self.assertEqual(response.status_code, 303)
        self.assertIn("тимчасовий файл друку", logs.output[0])
        self.command.assert_called_once()
        for path in self.upload_dir.iterdir():
            path.unlink()
        self.assert_no_uploads()

    def test_same_and_unsafe_names_get_distinct_contained_paths(self) -> None:
        paths = []
        with panel.app.test_request_context(
            "/print-upload", method="POST", data={
                "upload": (
                    BytesIO(b"first"), "../../Заява.pdf", "application/pdf",
                ),
            },
        ):
            path, error = panel.save_uploaded_print_file()
            self.assertIsNone(error)
            paths.append(path)
        with panel.app.test_request_context(
            "/print-upload", method="POST", data={
                "upload": (
                    BytesIO(b"second"), "../../Заява.pdf", "application/pdf",
                ),
            },
        ):
            path, error = panel.save_uploaded_print_file()
            self.assertIsNone(error)
            paths.append(path)
        self.assertNotEqual(*paths)
        for path, content in zip(paths, (b"first", b"second")):
            self.assertEqual(path.parent, self.upload_dir)
            self.assertEqual(path.suffix, ".pdf")
            self.assertEqual(path.read_bytes(), content)
            path.unlink()
        self.assert_no_uploads()


if __name__ == "__main__":
    unittest.main()
