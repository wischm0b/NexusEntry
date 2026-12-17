import unittest
from unittest.mock import patch

from diagnostic_console import DiagnosticConsole


class DiagnosticConsoleTests(unittest.TestCase):
    def test_help_lists_only_whitelisted_commands(self):
        result = DiagnosticConsole().execute("help")
        self.assertTrue(result["ok"])
        self.assertIn("status", result["output"])
        self.assertIn("camera", result["output"])

    def test_unknown_or_shell_command_is_rejected(self):
        for command in ("reboot", "status; id", "sudo status"):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    DiagnosticConsole().execute(command)

    @patch("diagnostic_console.subprocess.run")
    def test_command_is_executed_as_argument_list_without_shell(self, run):
        run.return_value.stdout = "up 2 hours\n"
        run.return_value.stderr = ""
        run.return_value.returncode = 0
        result = DiagnosticConsole().execute("uptime")
        self.assertTrue(result["ok"])
        args, kwargs = run.call_args
        self.assertEqual(["uptime"], args[0])
        self.assertNotIn("shell", kwargs)
        self.assertTrue(kwargs["capture_output"])


if __name__ == "__main__":
    unittest.main()
