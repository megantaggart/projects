"""Desktop preservation uses synthetic command runners only."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

spec=importlib.util.spec_from_file_location('prepare_worker_node',Path(__file__).parents[1]/'tools/prepare_worker_node.py')
worker=importlib.util.module_from_spec(spec);spec.loader.exec_module(worker)

class DesktopTests(unittest.TestCase):
    def test_workstation_does_not_change_target_or_stop_display_manager(self):
        run=Mock();worker.configure_display(run,True);run.assert_not_called()

    def test_headless_default_keeps_existing_behaviour(self):
        run=Mock(return_value=SimpleNamespace(stdout='loaded\n'))
        worker.configure_display(run)
        self.assertIn((['systemctl','set-default','multi-user.target'],),[call.args for call in run.call_args_list])
        for unit in ('gdm3.service','lightdm.service','sddm.service'):
            self.assertIn((['systemctl','disable','--now',unit],),[call.args for call in run.call_args_list])

    def test_ambiguous_desktop_setting_is_rejected_before_any_command(self):
        run=Mock()
        with self.assertRaises(ValueError):worker.configure_display(run,'false')
        run.assert_not_called()
