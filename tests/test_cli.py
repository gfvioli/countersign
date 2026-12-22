import contextlib
import io
import unittest

from countersign import __version__, cli


class CliTests(unittest.TestCase):
    def test_version(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as exc:
            cli.main(["--version"])
        self.assertEqual(exc.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"countersign {__version__}")

    def test_no_arguments_prints_help_and_succeeds(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([]), 0)
        self.assertIn("git agent-push", out.getvalue())

    def test_unknown_argument_is_a_usage_error(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            cli.main(["--no-such-flag"])
        self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
