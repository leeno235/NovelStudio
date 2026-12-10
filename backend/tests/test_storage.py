"""Regression cases use an isolated SQLite file and never call a paid model."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException
from backend.app import database, settings, storage, workspace
from backend.app.setting_ai import ExtractionResult, ExtractedSetting


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        replace = patch.object(database, "DB_PATH", Path(tmp.name)/"test.db")
        replace.start()
        self.addCleanup(replace.stop)
        reset = patch.dict(storage.state, epoch="initial",warning="")
        reset.start()
        self.addCleanup(reset.stop)
        from backend.app.main import init_database
        init_database()
        self.req=Mock(headers={})
        with closing(database.get_connection()) as c,c:
            c.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("A",),("B",)])

    def write(self,text,version=0):
        chapter=dict(title="序章",text=text,area="body",position=1,removed=False)
        return workspace.write_workspace(1,"chapter:legacy",workspace.Update(revision=version,content=chapter),self.req)

    def test_restore_and_undo(self):
        self.write("old")
        workspace.write_workspace(1,"history",workspace.Update(revision=0,content={"threads":[],"current":""}),self.req)
        name=storage.manual_backup(self.req)["name"]
        self.write("new",1)
        restore=lambda n: storage.restore(storage.Restore(name=n,confirm="恢复全部作品"),self.req)
        saved=restore(name)
        self.assertNotEqual(saved["epoch"],"initial")
        after=workspace.read_workspace(1,self.req)
        self.assertEqual(after["chapter:legacy"]["content"]["text"],"old")
        self.assertIn("history",after)
        self.assertEqual(workspace.read_workspace(2,self.req),{})
        restore(saved["safety"])
        self.assertEqual(workspace.read_workspace(1,self.req)["chapter:legacy"]["content"]["text"],"new")

    def test_damaged_backup_and_wrong_confirmation(self):
        self.write("keep")
        name=storage.create_snapshot("manual")
        with self.assertRaises(HTTPException):
            storage.restore(storage.Restore(name=name,confirm=""),self.req)
        path=storage.snapshot_file(name)
        path.write_bytes(b"bad")
        with self.assertRaises(HTTPException):
            storage.restore(storage.Restore(name=name,confirm="恢复全部作品"),self.req)
        self.assertEqual(workspace.read_workspace(1,self.req)["chapter:legacy"]["content"]["text"],"keep")

    def test_revision_conflict_and_startup(self):
        self.write("one")
        with self.assertRaises(HTTPException) as err:
            self.write("stale")
        self.assertEqual(err.exception.status_code,409)
        storage.initialize_storage()
        storage.initialize_storage()
        self.assertEqual(len(list(storage.folder().glob("daily-*"))),1)

    def test_model_outage_keeps_input_and_allows_existing_approval(self):
        source=settings.save_setting_input(1,settings.SettingInput(original_text="林岚是医生"))
        with patch.dict("os.environ", NOVELSTUDIO_OLLAMA_MODEL=""):
            with self.assertRaises(HTTPException) as err:
                settings.extract_setting_input(1,source["id"])
            self.assertEqual(err.exception.status_code,503)
            self.assertIsNone(settings.read_setting_input(1,source["id"])["input"]["extracted_at"])
            self.write("离线写作")
        result=ExtractionResult(candidates=[ExtractedSetting(subject="林岚",attribute="职业",value="医生")])
        with patch.object(settings,"extract_settings",return_value=result):
            candidate=settings.extract_setting_input(1,source["id"])["candidates"][0]
        self.assertFalse(settings.list_settings(1))
        plan=settings.Confirmation(selections=[settings.Selection(candidate_id=candidate["id"])])
        with patch.dict("os.environ", NOVELSTUDIO_OLLAMA_MODEL=""):
            for _ in range(2):
                settings.confirm_setting_changes(1,"once",plan)
            self.assertEqual(len(settings.list_settings(1)),1)
            self.assertFalse(settings.list_settings(2))
