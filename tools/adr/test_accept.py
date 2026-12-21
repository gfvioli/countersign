import tempfile
import unittest
from pathlib import Path

from accept import main


class AdrAcceptTests(unittest.TestCase):
    def test_accepts_new_adr_supersedes_old_and_updates_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adr_dir = Path(tmp) / "docs" / "adr"
            adr_dir.mkdir(parents=True)

            old_adr = adr_dir / "0001-initial.md"
            old_adr.write_text("# 0001\n\n- **Status:** Accepted (2026-12-01, gfvioli; #1)\n")

            new_adr = adr_dir / "0002-replacement.md"
            new_adr.write_text(
                "# 0002\n\n- **Status:** Proposed\n- **Supersedes:** [0001](0001-initial.md)\n"
            )

            readme = adr_dir / "README.md"
            readme.write_text(
                "| # | Decision | Status |\n"
                "| --- | --- | --- |\n"
                "| [0001](0001-initial.md) | Initial | Accepted |\n"
                "| [0002](0002-replacement.md) | Replacement | Proposed |\n"
            )

            rc = main(
                [
                    "--approver",
                    "gfvioli",
                    "--pr",
                    "42",
                    "--date",
                    "2026-12-21",
                    str(new_adr),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertIn("Accepted (2026-12-21, gfvioli; #42)", new_adr.read_text())
            self.assertIn(
                "Superseded by [0002](0002-replacement.md) (2026-12-21, gfvioli; #42)",
                old_adr.read_text(),
            )
            idx = readme.read_text()
            self.assertIn("| [0001](0001-initial.md) | Initial | Superseded by [0002](0002-replacement.md) |", idx)
            self.assertIn("| [0002](0002-replacement.md) | Replacement | Accepted |", idx)

    def test_accepts_proposed_amendment_without_touching_accepted_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adr_dir = Path(tmp) / "docs" / "adr"
            adr_dir.mkdir(parents=True)
            adr = adr_dir / "0001-initial.md"
            adr.write_text(
                "# 0001\n\n"
                "- **Status:** Accepted (2026-12-01, gfvioli; #1)\n\n"
                "## Amendment (2026-12-21, Proposed): tighten bound\n"
            )

            rc = main(["--approver", "gfvioli", "--pr", "55", "--date", "2026-12-21", str(adr)])
            self.assertEqual(rc, 0)
            txt = adr.read_text()
            self.assertIn("- **Status:** Accepted (2026-12-01, gfvioli; #1)", txt)
            self.assertIn("## Amendment (2026-12-21, gfvioli; #55): tighten bound", txt)


if __name__ == "__main__":
    unittest.main()
