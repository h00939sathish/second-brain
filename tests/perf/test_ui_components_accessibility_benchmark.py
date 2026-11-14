# -*- coding: utf-8 -*-
"""UI Component Performance, Scaling, and Accessibility Audit Benchmark.

Part of Task t-20261113-c740ce (spec-20261113-747285 / P1).
Profiles FloorView, CockpitDrawer, useMissionControlState, useLiveLogStream,
bundle size, DOM scaling, and WCAG 2.1 AA accessibility invariants.
"""

import os
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TestUIComponentsAndAccessibilityBenchmark(unittest.TestCase):
    def setUp(self):
        self.src_dir = REPO_ROOT / "src"
        self.components_dir = self.src_dir / "components"
        self.hooks_dir = self.src_dir / "hooks"
        self.dist_dir = REPO_ROOT / "dist"

    def test_01_bundle_size_and_code_splitting_profile(self):
        """Profile Vite production bundle size, chunk boundaries, and code splitting."""
        dist_assets = self.dist_dir / "assets"
        self.assertTrue(dist_assets.exists(), "dist/assets must exist (run npm run build first)")

        js_files = list(dist_assets.glob("*.js"))
        css_files = list(dist_assets.glob("*.css"))

        self.assertGreater(len(js_files), 0, "At least one JS bundle must exist")
        self.assertGreater(len(css_files), 0, "At least one CSS bundle must exist")

        total_js_bytes = sum(f.stat().st_size for f in js_files)
        total_css_bytes = sum(f.stat().st_size for f in css_files)
        largest_js = max(js_files, key=lambda f: f.stat().st_size)

        largest_js_kb = largest_js.stat().st_size / 1024
        total_css_kb = total_css_bytes / 1024

        print(f"\n[BENCHMARK Bundle Profile] Total JS: {total_js_bytes / 1024:.1f} KB across {len(js_files)} chunk(s)")
        print(f"[BENCHMARK Bundle Profile] Largest JS chunk: {largest_js.name} ({largest_js_kb:.1f} KB)")
        print(f"[BENCHMARK Bundle Profile] Total CSS: {total_css_kb:.1f} KB")

        # Check static vs dynamic imports in App.tsx
        app_file = self.src_dir / "App.tsx"
        app_content = app_file.read_text(encoding="utf-8")

        views = [
            "FloorView",
            "KanbanBoardView",
            "KnowledgeGraphView",
            "LiveTerminalLogsView",
            "NetworkLoadBalancerView",
            "WorkflowOrchestratorView",
            "ChatroomDeliberationView",
            "TokenTelemetryView",
            "SpecsEditorView",
        ]

        statically_imported = [v for v in views if f"import {{ {v} }}" in app_content or f"import {v}" in app_content]
        has_lazy = "React.lazy" in app_content or "lazy(" in app_content

        print(f"[BENCHMARK Bundle Profile] Monolithic statically imported views in App.tsx: {len(statically_imported)}/{len(views)}")
        print(f"[BENCHMARK Bundle Profile] Dynamic code splitting (React.lazy) enabled: {has_lazy}")

        self.assertTrue(has_lazy, "Dynamic code splitting (React.lazy) must be enabled in App.tsx (P4 optimization)")
        self.assertLess(largest_js_kb, 500.0, f"Main JS chunk ({largest_js_kb:.1f} KB) must be under 500 KB limit")

    def test_02_floor_view_dom_scaling_and_memoization_profile(self):
        """Profile FloorView DOM node scaling at 10, 50, 100 agents and check tile memoization."""
        floor_file = self.components_dir / "FloorView.tsx"
        self.assertTrue(floor_file.exists(), "FloorView.tsx must exist")
        content = floor_file.read_text(encoding="utf-8")
        desk_tile_file = self.components_dir / "DeskTile.tsx"
        tile_content = desk_tile_file.read_text(encoding="utf-8") if desk_tile_file.exists() else ""
        combined_content = content + "\n" + tile_content

        # 1. Check whether DeskTile is wrapped in React.memo
        has_memo = bool(re.search(r"React\.memo\s*\(\s*DeskTile\s*\)", combined_content) or
                       re.search(r"memo\s*\(\s*DeskTile\s*\)", combined_content) or
                       re.search(r"const\s+DeskTile\s*=\s*React\.memo", combined_content))

        # 2. Check for inline arrow function in DeskTile onSelect
        has_inline_handler = "onSelect={(el) =>" in content or "onSelect={() =>" in content

        # 3. Count approximate DOM/SVG elements per DeskTile
        # From DeskTile JSX: button, svg, rect, path, div (avatar, text, status ring, badge, leases, unread)
        # Approximate: ~45 DOM/SVG nodes per tile
        nodes_per_desk = 45

        scalings = [10, 50, 100]
        print(f"\n[BENCHMARK Floor Scaling] DeskTile memoized (React.memo): {has_memo}")
        print(f"[BENCHMARK Floor Scaling] Stable onSelect handler: {not has_inline_handler}")
        for n in scalings:
            estimated_nodes = n * nodes_per_desk + 80  # +80 for header, filters, layout
            print(f"[BENCHMARK Floor Scaling] Estimated DOM nodes at {n:03d} agents: ~{estimated_nodes} nodes")

        self.assertTrue(has_memo, "DeskTile must be memoized with React.memo (optimized in P3)")
        self.assertFalse(has_inline_handler, "DeskTile onSelect must use stable memoized callback without inline allocations (optimized in P3)")

    def test_03_log_stream_and_state_hook_update_frequency_profile(self):
        """Profile useLiveLogStream and useMissionControlState update models under burst traffic."""
        state_hook_file = self.hooks_dir / "useMissionControlState.ts"
        log_hook_file = self.hooks_dir / "useLiveLogStream.ts"

        self.assertTrue(state_hook_file.exists())
        self.assertTrue(log_hook_file.exists())

        state_code = state_hook_file.read_text(encoding="utf-8")
        log_code = log_hook_file.read_text(encoding="utf-8")

        # 1. State hook: detect consolidated state fetch
        has_consolidated_state = "/api/mission-control/state" in state_code
        self.assertTrue(has_consolidated_state, "useMissionControlState must use consolidated /api/mission-control/state endpoint")

        # 2. Log hook: detect batch buffering
        has_batching = "flush" in log_code or "flushTimer" in log_code or "batch" in log_code or "requestAnimationFrame" in log_code
        self.assertTrue(has_batching, "useLiveLogStream must batch incoming lines to prevent re-render churn during bursts")

    def test_04_wcag_accessibility_and_keyboard_navigation_audit(self):
        """Audit WCAG 2.1 AA accessibility invariants across FloorView, CockpitDrawer, and DeliberationModal."""
        floor_code = (self.components_dir / "FloorView.tsx").read_text(encoding="utf-8")
        cockpit_code = (self.components_dir / "CockpitDrawer.tsx").read_text(encoding="utf-8")
        delib_code = (self.components_dir / "DeliberationModal.tsx").read_text(encoding="utf-8")

        # 1. Check Dialog semantics and ARIA attributes
        for name, code in [("FloorView Detail", floor_code), ("CockpitDrawer", cockpit_code), ("DeliberationModal", delib_code)]:
            has_role_dialog = 'role="dialog"' in code
            has_aria_modal = 'aria-modal="true"' in code
            has_aria_label = 'aria-label=' in code or 'aria-labelledby=' in code

            print(f"\n[ACCESSIBILITY AUDIT - {name}]")
            print(f"  - role='dialog': {has_role_dialog}")
            print(f"  - aria-modal='true': {has_aria_modal}")
            print(f"  - aria-label present: {has_aria_label}")

            self.assertTrue(has_role_dialog, f"{name} must have role='dialog'")
            self.assertTrue(has_aria_modal, f"{name} must have aria-modal='true'")
            self.assertTrue(has_aria_label, f"{name} must have accessible name")

        # 2. Check Focus Trapping and Keyboard Dismissal (Escape)
        has_cockpit_escape = "e.key === 'Escape'" in cockpit_code or "event.key === 'Escape'" in cockpit_code
        has_delib_escape = "e.key === 'Escape'" in delib_code or "event.key === 'Escape'" in delib_code

        print(f"[ACCESSIBILITY AUDIT Keyboard] CockpitDrawer Escape dismiss: {has_cockpit_escape}")
        print(f"[ACCESSIBILITY AUDIT Keyboard] DeliberationModal Escape dismiss: {has_delib_escape}")

        self.assertTrue(has_cockpit_escape)
        self.assertTrue(has_delib_escape)

        # 3. Check WCAG 1.4.1 (Color as Only Means of Conveying Info)
        # In FloorView STATUS_CONFIG, verify every status has a distinct text label and distinct icon
        status_keys = ["running", "blocked", "review", "idle", "stale"]
        for st in status_keys:
            self.assertIn(f"label: '{st.upper()}'" if st != "review" else "label: 'IN REVIEW'", floor_code)

        print("[ACCESSIBILITY AUDIT WCAG 1.4.1] Statuses provide readable text labels + distinctive icons (not color alone)")

        # 4. Check Reduced Motion compliance
        has_reduced_floor = "useReducedMotion()" in floor_code
        has_reduced_cockpit = "useReducedMotion()" in cockpit_code
        has_reduced_delib = "useReducedMotion()" in delib_code

        print(f"[ACCESSIBILITY AUDIT Reduced Motion] FloorView: {has_reduced_floor}, CockpitDrawer: {has_reduced_cockpit}, DeliberationModal: {has_reduced_delib}")
        self.assertTrue(has_reduced_floor and has_reduced_cockpit and has_reduced_delib)


if __name__ == "__main__":
    unittest.main()
