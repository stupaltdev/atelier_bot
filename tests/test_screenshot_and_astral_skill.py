import asyncio
import base64
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import atelier_agent.agent_skills as agent_skills
import atelier_agent.runtime as runtime_mod
from atelier_agent.runtime import ATELIER_TOOLS, WORKER_TOOLS, AgentRuntime, RuntimeConfig
from atelier_agent.screenshot import render_screenshot


class AstralDesignSkillTests(unittest.TestCase):
    def test_bundled_astral_design_skill_loads_and_has_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = agent_skills.skill_dirs(tmp)
            skills = agent_skills.load_skills(dirs)
            by_name = {s.name: s for s in skills}
            self.assertIn("atelier", by_name)
            self.assertIn("astral-design", by_name)

            astral = by_name["astral-design"]
            self.assertIn("Frontend design", astral.description)
            skill_root = astral.path.parent
            for rel in (
                "SKILL.md",
                "LICENSE",
                "examples/review-checklist.md",
                "references/banned-patterns.md",
                "references/build-loop.md",
                "references/colour-palettes.md",
                "references/expressive.md",
                "references/operational.md",
                "references/stack-recipes.md",
            ):
                self.assertTrue((skill_root / rel).is_file(), f"missing {rel}")

            skill_md = (skill_root / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("## Products and simulations", skill_md)
            self.assertIn("Keep screenshot review proportional", skill_md)

            build_loop = (skill_root / "references/build-loop.md").read_text(encoding="utf-8")
            self.assertIn("render_screenshot", build_loop)
            self.assertNotIn("google-chrome", build_loop)

            prompt_block = agent_skills.skills_prompt(skills)
            self.assertIn('<skill name="astral-design">', prompt_block)


class ScreenshotRendererTests(unittest.TestCase):
    def test_responsive_grid_desktop_vs_mobile(self):
        html = """<!doctype html>
<html><head><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: sans-serif; padding: 24px; background: #f7f4ee; color: #161614; }
.grid { display: grid; grid-template-columns: repeat(12, 1fr); gap: 16px; }
.a { grid-column: 1 / 5; padding: 12px; border: 1px solid #161614; }
.b { grid-column: 5 / 13; padding: 12px; border: 1px solid #c83e2b; }
@media (max-width: 600px) {
  .grid { grid-template-columns: 1fr; }
  .a, .b { grid-column: 1 / -1; }
}
</style></head><body>
<main class="grid">
  <section class="a"><h2>Panel A</h2><p>Left side</p></section>
  <section class="b"><h2>Panel B</h2><p>Right side</p></section>
</main>
</body></html>"""

        desk = render_screenshot(html=html, width=1200, height=900)
        mob = render_screenshot(html=html, width=390, height=844)

        self.assertEqual((desk["width"], desk["height"]), (1200, 900))
        self.assertEqual((mob["width"], mob["height"]), (390, 844))
        self.assertFalse(desk["overflow_x"])
        self.assertFalse(mob["overflow_x"])
        self.assertEqual(desk["collisions"], [])
        self.assertEqual(mob["collisions"], [])
        # Stacked on mobile -> taller content than side-by-side desktop.
        self.assertGreater(mob["content_height"], desk["content_height"])

        png_bytes = base64.b64decode(desk["data_base64"])
        with Image.open(io.BytesIO(png_bytes)) as im:
            self.assertEqual(im.size, (1200, 900))

    def test_detects_horizontal_overflow_and_text_collisions_without_ancestor_false_positives(self):
        html = """<!doctype html>
<html><head><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: sans-serif; position: relative; }
.wide { width: 520px; height: 40px; }
.o1 { position: absolute; top: 80px; left: 10px; }
.o2 { position: absolute; top: 82px; left: 15px; }
</style></head><body>
<section><p>Parent text <strong>inline child</strong> stays clean</p></section>
<div class="wide">Overflowing strip</div>
<div class="o1">First colliding label</div>
<div class="o2">Second colliding label</div>
</body></html>"""

        res = render_screenshot(html=html, width=390, height=400)
        self.assertTrue(res["overflow_x"])
        self.assertTrue(any("Overflowing strip" in item for item in res["overflow_elements"]))
        self.assertTrue(
            any(
                ("First colliding label" in a and "Second colliding label" in b)
                or ("Second colliding label" in a and "First colliding label" in b)
                for a, b in res["collisions"]
            )
        )
        # Ancestor <p> and inline <strong> must not report as a collision.
        self.assertFalse(
            any("inline child" in a or "inline child" in b for a, b in res["collisions"])
        )

    def test_workspace_relative_resources_and_security_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "site"
            (root / "pages").mkdir(parents=True)
            (root / "style.css").write_text(
                "body { margin: 0; background: #102030; color: #ffffff; }",
                encoding="utf-8",
            )
            (root / "pages" / "about.html").write_text(
                '<!doctype html><html><head><link rel="stylesheet" href="../style.css"></head><body><h1>About</h1></body></html>',
                encoding="utf-8",
            )
            outside = Path(tmp) / "secret.html"
            outside.write_text("<h1>secret</h1>", encoding="utf-8")
            os.symlink(outside, root / "escape.html")

            res = render_screenshot(root_dir=str(root), path="pages/about.html", width=400, height=200)
            with Image.open(io.BytesIO(base64.b64decode(res["data_base64"]))) as im:
                self.assertEqual(im.getpixel((380, 180))[:3], (16, 32, 48))

            # Root-absolute links break when published under /<site-name>/, so they must not resolve here either.
            (root / "abs.html").write_text(
                '<!doctype html><html><head><link rel="stylesheet" href="/style.css"></head><body><h1>Abs</h1></body></html>',
                encoding="utf-8",
            )
            abs_res = render_screenshot(root_dir=str(root), path="abs.html", width=400, height=200)
            with Image.open(io.BytesIO(base64.b64decode(abs_res["data_base64"]))) as im:
                self.assertEqual(im.getpixel((380, 180))[:3], (255, 255, 255))

            with self.assertRaises(ValueError):
                render_screenshot(root_dir=str(root), path="../secret.html", width=400, height=200)
            with self.assertRaises(ValueError):
                render_screenshot(root_dir=str(root), path="escape.html", width=400, height=200)

    def test_svg_full_page_and_dark_color_scheme(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100"><rect width="200" height="100" fill="#2563eb"/></svg>'
        svg_res = render_screenshot(html=svg, width=200, height=100)
        with Image.open(io.BytesIO(base64.b64decode(svg_res["data_base64"]))) as im:
            self.assertEqual(im.getpixel((100, 50))[:3], (37, 99, 235))

        dark_html = """<!doctype html><html><head><style>
        html,body{margin:0;background:#ffffff;color:#000000;}
        @media(prefers-color-scheme:dark){html,body{background:#111111;color:#eeeeee;}}
        .tall{height:1200px;}
        </style></head><body><div class="tall">Dark full page</div></body></html>"""
        dark_res = render_screenshot(html=dark_html, width=390, full_page=True, color_scheme="dark")
        self.assertEqual(dark_res["width"], 390)
        self.assertGreaterEqual(dark_res["height"], 1200)
        with Image.open(io.BytesIO(base64.b64decode(dark_res["data_base64"]))) as im:
            self.assertEqual(im.getpixel((380, 1100))[:3], (17, 17, 17))


    def test_remote_stylesheet_link_does_not_blank_the_render(self):
        html = """<!doctype html><html><head>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link href="https://fonts.googleapis.com/css2?family=Fraunces:wght@700&display=swap" rel="stylesheet">
        <link rel="stylesheet" href="//cdn.example.com/x.css">
        <style>html,body{margin:0;background:#fe9;font:40px Fraunces,serif}</style>
        </head><body><h1 id="title">Remote font fallback</h1></body></html>"""
        res = render_screenshot(html=html, width=600, height=300)
        self.assertGreater(res["content_height"], 0)
        with Image.open(io.BytesIO(base64.b64decode(res["data_base64"]))) as im:
            self.assertEqual(im.getpixel((590, 290))[:3], (255, 238, 153))

class ScreenshotLimitsTests(unittest.TestCase):
    def test_full_page_taller_than_engine_limit_is_cropped_not_failed(self):
        res = render_screenshot(
            html='<body style="margin:0"><div style="height:20000px">very tall page</div></body>',
            width=1200,
            full_page=True,
        )
        self.assertEqual((res["width"], res["height"]), (1200, 4000))
        self.assertTrue(res["cropped"])


class RuntimeWorkerSkillsAndToolsTests(unittest.TestCase):
    def test_tool_lists_and_worker_system_prompt_include_skills_and_screenshot(self):
        self.assertEqual(runtime_mod.JOB_TIMEOUT, 30 * 60)
        self.assertIn("render_screenshot", ATELIER_TOOLS.split(","))
        self.assertIn("codemode", ATELIER_TOOLS.split(","))
        self.assertIn("load_skill", WORKER_TOOLS.split(","))
        self.assertIn("render_screenshot", WORKER_TOOLS.split(","))
        self.assertIn("codemode", WORKER_TOOLS.split(","))
        for flags in (runtime_mod.PI_FLAGS, runtime_mod.WORKER_FLAGS):
            idx = flags.index("-e")
            self.assertEqual(flags[idx + 1], "builtin:codemode")

        with tempfile.TemporaryDirectory() as tmp:
            dirs = agent_skills.skill_dirs(tmp)
            cfg = RuntimeConfig(
                provider="test",
                model="test-model",
                api_key="sk-test",
                exa_api_key=None,
                db_path=str(Path(tmp) / "db.sqlite"),
                data_dir=tmp,
                system_prompt="sys",
                skill_dirs=dirs,
                guild_id=123,
            )
            rt = AgentRuntime(pi_bin="/bin/true")
            agent_dir = rt._prepare_agent_dir(cfg)
            env = rt._base_env(cfg, agent_dir)
            self.assertTrue(env.get("ATELIER_PYTHON"))

            captured: dict = {}

            async def fake_start(args, cwd, env, config, *, label):
                captured["args"] = args
                captured["env"] = env
                raise runtime_mod.AgentError("stop-test")

            async def run():
                with patch.object(rt, "_start", side_effect=fake_start):
                    with self.assertRaises(runtime_mod.AgentError):
                        await rt.run_job(1, cfg, "build a site")

            asyncio.run(run())
            args = captured["args"]
            sp_idx = args.index("--system-prompt")
            worker_sp = args[sp_idx + 1]
            self.assertIn('<skill name="astral-design">', worker_sp)
            self.assertIn("render_screenshot", worker_sp)
            self.assertEqual(captured["env"]["ATELIER_PYTHON"], env["ATELIER_PYTHON"])


if __name__ == "__main__":
    unittest.main()
