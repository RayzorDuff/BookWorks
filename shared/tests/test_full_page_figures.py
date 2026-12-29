from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest



ROOT = Path(__file__).resolve().parents[2]


class FullPageFigureFilterTests(unittest.TestCase):
    def test_latex_full_page_figure_relaxes_float_limits_locally(self):
        pandoc = shutil.which("pandoc")
        if not pandoc:
            self.skipTest("pandoc is not installed")

        source = '''::: {.full-page-figure}\n![Tall audit map](map.svg){#fig-tall width=6.5in}\n\n*Figure note remains with the map.*\n:::\n'''
        with tempfile.TemporaryDirectory() as td:
            source_path = Path(td) / "fixture.md"
            source_path.write_text(source, encoding="utf-8")
            proc = subprocess.run(
                [
                    pandoc,
                    str(source_path),
                    "--lua-filter",
                    str(ROOT / "shared/pandoc/full_page_figures.lua"),
                    "-t",
                    "latex",
                ],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

        latex = proc.stdout
        group = r"\begingroup\makeatletter\def\fps@figure{!htbp}\makeatother"
        self.assertIn(group, latex)
        self.assertIn(r"\begin{figure}", latex)
        self.assertIn(r"\endgroup", latex)
        self.assertLess(latex.index(group), latex.index(r"\begin{figure}"))
        self.assertLess(latex.index(r"\end{figure}"), latex.index(r"\endgroup"))
        self.assertIn("Figure note remains with the map", latex)

    def test_docx_break_behavior_does_not_gain_latex_controls(self):
        text = (ROOT / "shared/pandoc/full_page_figures.lua").read_text(encoding="utf-8")
        self.assertIn('w:type="page"', text)
        self.assertIn("if not format:match('latex') then", text)


if __name__ == "__main__":
    unittest.main()
