import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from firetrack.webui import WebConfig, _best_calibration_log_path, _calibration_log_status, serve_webui


FLIGHT_CSV = (
    "utc_time_us,boot_time_us,lat_deg,lon_deg,alt_amsl_m,source_log,clock_spread_us\n"
    "1790000000000000,1000000,40,-86,150,flight.ulg,1000\n"
    "1790000001000000,2000000,40,-86,151,flight.ulg,1000\n"
)


class FlightCsvUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = WebConfig(Path(self.temp.name) / "work")

    def upload(self, members):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        payload = buffer.getvalue()
        with patch("firetrack.webui.ThreadingHTTPServer") as server, \
                patch("firetrack.webui.ClassificationService"), \
                patch("firetrack.webui.probe", return_value=(30, 1080, 1920)):
            serve_webui(work_root=self.cfg.work_root, host="127.0.0.1", port=0)
            handler = object.__new__(server.call_args.args[1])
            handler.headers = {"Content-Length": str(len(payload))}
            handler.rfile = io.BytesIO(payload)
            with patch.object(handler, "_json") as response:
                handler._handle_nomocap_upload_zip({"bucket": ["calibration"], "name": ["calibration.zip"]})
                return response.call_args.args

    def test_zip_stores_one_shared_csv_and_camera_sidecars(self):
        response = self.upload({
            "run/cam1/video.mp4": b"video",
            "run/cam1/metadata.json": json.dumps({"startTime": 1_790_000_000_000_000,
                                                       "endTime": 1_790_000_002_000_000}),
            "run/cam1/camera.json": "{}",
            "run/cam1/gps.csv": "phone gps",
            "run/flight_reference.csv": FLIGHT_CSV,
            "run/old.BIN": b"not accepted",
        })
        self.assertEqual(response[0], 200)
        self.assertEqual(self.cfg.flight_csv.read_text(), FLIGHT_CSV)
        self.assertEqual((self.cfg.uploads_root / "cam1/gps.csv").read_text(), "phone gps")
        self.assertEqual(_best_calibration_log_path(self.cfg), self.cfg.flight_csv)
        self.assertTrue(_calibration_log_status(self.cfg)["present"])
        self.assertFalse((self.cfg.calibration_logs_root / "old.BIN").exists())

    def test_duplicate_shared_csv_is_rejected_before_extraction(self):
        response = self.upload({
            "run/flight_reference.csv": FLIGHT_CSV,
            "other/flight_reference.csv": FLIGHT_CSV,
        })
        self.assertEqual(response[0], 400)
        self.assertIn("only one flight_reference.csv", response[1]["error"])
        self.assertFalse(self.cfg.flight_csv.exists())

    def test_separate_csv_upload_validates_before_replacing_current_file(self):
        def post(data):
            payload = data.encode()
            with patch("firetrack.webui.ThreadingHTTPServer") as server, \
                    patch("firetrack.webui.ClassificationService"):
                serve_webui(work_root=self.cfg.work_root, host="127.0.0.1", port=0)
                handler = object.__new__(server.call_args.args[1])
                handler.headers = {"Content-Length": str(len(payload))}
                handler.rfile = io.BytesIO(payload)
                with patch.object(handler, "_json") as response:
                    handler._handle_calibration_log({"name": ["positions.csv"]})
                    return response.call_args.args

        self.assertEqual(post(FLIGHT_CSV)[0], 200)
        self.assertEqual(post("bad_header\n1\n")[0], 400)
        self.assertEqual(self.cfg.flight_csv.read_text(), FLIGHT_CSV)


if __name__ == "__main__":
    unittest.main()
