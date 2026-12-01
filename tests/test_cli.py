import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from catalog_mirror.cli import main
from catalog_mirror.store import Store


class CLITests(unittest.TestCase):
    def test_upcoming_only_exports_without_ma_requests_and_reports_failure(self):
        for status, expected_exit in (("success", 0), ("partial", 1)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                config = root / "settings.json"
                config.write_text(json.dumps({"database": str(root / "catalog.sqlite"),
                                              "export_directory": str(root / "data"), "sheet_id": ""}))
                def refresh(store, settings):
                    run_id = store.start_run("upcoming_feed")
                    metrics = {"status": status, "records_remaining": None, "estimated_coverage": None,
                               "estimated_confidence": None, "error_summary": []}
                    store.set_checkpoint("upcoming_feed", {"status": status, "upcoming_count": 0,
                                                           "last_success_at": "2030-01-01T00:00:00Z"})
                    store.finish_run(run_id, **metrics)
                    return {"run_id": run_id, "processed": 0, **metrics}
                output = io.StringIO()
                with patch("catalog_mirror.cli.run_upcoming_sync", side_effect=refresh), \
                     patch("catalog_mirror.cli.Transport") as transport, \
                     patch("catalog_mirror.cli.ApiSource") as api, \
                     patch("catalog_mirror.cli.WebsiteSource") as website, \
                     patch.dict("os.environ", {"GOOGLE_SHEET_ID": ""}), contextlib.redirect_stdout(output):
                    self.assertEqual(main(["--config", str(config), "sync-upcoming"]), expected_exit)
                transport.assert_not_called()
                api.assert_not_called()
                website.assert_not_called()
                report = json.loads(output.getvalue())
                manifest = json.loads((root / "data" / "manifest.json").read_text())
                self.assertEqual(report["upcoming_feed"]["status"], status)
                self.assertEqual(manifest["upcoming_feed"], report["upcoming_feed"])

    def test_sheets_only_failure_is_observable_and_never_requests_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); config=root/'settings.json'
            config.write_text(json.dumps({'database':str(root/'catalog.sqlite'),
                'export_directory':str(root/'data'),'sheet_id':'test-sheet'}))
            with patch('catalog_mirror.cli.Transport') as transport, patch.dict('os.environ',
                    {'GOOGLE_SERVICE_ACCOUNT_JSON':'','GOOGLE_SHEET_ID':''}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--config',str(config),'sync-sheets']),1)
                transport.assert_not_called()
            with Store(root/'catalog.sqlite') as store:
                self.assertEqual(store.runs(1)[0]['sheets_status'],'failed')

    def test_init_export_and_summary_without_source_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=root/'settings.json'
            config.write_text(json.dumps({'database':str(root/'catalog.sqlite'),'export_directory':str(root/'data')}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--config',str(config),'init']),0)
                self.assertEqual(main(['--config',str(config),'export']),0)
                self.assertEqual(main(['--config',str(config),'summary']),0)
            manifest=json.loads((root/'data'/'manifest.json').read_text())
            self.assertEqual(manifest['total_records'],0)
            summary=json.loads((root/'data'/manifest['summary']).read_text())
            self.assertIsNone(summary['estimated_coverage'])

    def test_missing_sheets_credentials_records_partial_without_erasing_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); config=root/'settings.json'
            settings={'database':str(root/'catalog.sqlite'),'export_directory':str(root/'data'),
                'user_agent':'CatalogMirrorTest/1','api_base_url':'https://metal-api.dev',
                'website_base_url':'https://www.metal-archives.com','sheet_id':'test-sheet'}
            config.write_text(json.dumps(settings))
            with patch('catalog_mirror.cli.ApiSource') as api,patch('catalog_mirror.cli.WebsiteSource') as website,patch('catalog_mirror.cli.Transport'),patch.dict('os.environ',{'GOOGLE_SERVICE_ACCOUNT_JSON':'','GOOGLE_SHEET_ID':''}):
                api.return_value.probe.return_value={'status':'unavailable'}
                website.return_value.probe.return_value={'status':'blocked'}
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(['--config',str(config),'sync','--mode','test','--limit','1']),0)
            with Store(root/'catalog.sqlite') as store:
                run=store.runs(1)[0]
                self.assertEqual(run['status'],'partial')
                self.assertEqual(run['sheets_status'],'failed')
                self.assertEqual(store.summary()['total_records'],0)


if __name__=='__main__': unittest.main()
