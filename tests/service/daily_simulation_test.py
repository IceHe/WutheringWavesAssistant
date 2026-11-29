import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src.config.config import CombatBackend, Config
from src.core.combat.backend import combat_backend
from src.core.geometry import TextBox
from src.core.i18n import I18nText, I18nTr, Language
from src.core.runtime import RuntimeConfig
from src.core.task import TaskStatus
from src.core.workflow import TaskSpec
from src.service import daily_workflow


class DailySimulationTest(unittest.TestCase):
    def test_simulation_routes_through_the_selected_backend_and_stops_before_leaving(self):
        for backend in CombatBackend:
            for succeeded in (True, False):
                with self.subTest(backend=backend, succeeded=succeeded):
                    self.run_simulation(backend, succeeded)

    def run_simulation(self, backend, succeeded):
        config = Config.from_dict({
            "Game": {"CombatBackend": backend},
            "Daily": {"SimulationChallenge": I18nText.EnergyCore, "SimulationChallengeOpen": True},
        }).to_dict()
        ctx = SimpleNamespace(
            tr=I18nTr(Language.ZH), scaler=Mock(), control_service=Mock(), img_service=Mock(),
            spec=TaskSpec(user_config=config), runtime=SimpleNamespace(cfg=RuntimeConfig(config)),
        )
        local = daily_workflow.DailyWorkflow(ctx).local
        self.assertEqual(daily_workflow.doMaterialCollection(ctx, local), I18nText.SimulationChallenge)

        ui, combat, timeline = Mock(), Mock(), Mock()
        timeline.attach_mock(ui, "ui")
        timeline.attach_mock(combat, "combat")
        for method in ("activate", "esc", "sleep", "snapshot", "pick_up"):
            getattr(ui, method).return_value = ui
        ui.wait.return_value.until.side_effect = lambda check: check()
        tr = ctx.tr
        row = [I18nText.EnergyCore, I18nText.Challenge, I18nText.WeaponExp]
        boxes = [TextBox(400, y, 500, y + 15, tr(key).raw, 1.0) for y, key in enumerate(row, 120)]
        visible = {
            str(tr(I18nText.FilterToViewRewardsForEachPhase)): True,
            str(tr(I18nText.EnergyCore)): [boxes[0]],
            str(tr(row)): boxes,
            str(tr(I18nText.Match)): True,
            str(tr(I18nText.StartChallenge)): True,
            str(tr(I18nText.SimulationChallengeComplete)): succeeded,
            str(tr(I18nText.SimulationChallengeFailed)): not succeeded,
            str(tr(I18nText.SimulationClaim)): True,
            str(tr([I18nText.SimulationExit, I18nText.SimulationRestart])): True,
        }
        ui.search.side_effect = lambda query, *_: visible.get(str(query))

        def create(context, control, images):
            self.assertEqual(combat_backend(context.spec), backend)
            return combat

        with (
            patch.object(daily_workflow, "UIOp", return_value=ui),
            patch.object(daily_workflow, "RoiEx"),
            patch.object(daily_workflow.Slider, "points", return_value=[object()]),
            patch.object(daily_workflow, "query_waveplate_guidebook", return_value=(40, 0)),
            patch.object(daily_workflow, "query_waveplate_claim_rewards", return_value=(40, 0)),
            patch.object(daily_workflow, "move_and_scan_dialogue", return_value=True),
            patch.object(daily_workflow, "create_combat_system", side_effect=create) as factory,
        ):
            self.assertEqual(daily_workflow.doSimulationChallenge(ctx, local), succeeded)

        factory.assert_called_once_with(ctx, ctx.control_service, ctx.img_service)
        self.assertIs(local.combat_system, combat)
        combat.start.assert_called_once_with(3.5)
        combat.stop.assert_called_once_with(join=True)
        self.assertEqual(local.doubleDropSimulationChallengeFSM.status, TaskStatus.COMPLETED)
        self.assertEqual(local.doubleDropForgeryChallengeFSM.status, TaskStatus.PENDING)
        if succeeded:
            self.assertEqual(local.energyCoreFSM.status, TaskStatus.COMPLETED)
            ui.click_text.assert_any_call(tr(I18nText.SimulationClaim), delay=0.4)
        else:
            self.assertLess(timeline.mock_calls.index(call.combat.stop(join=True)),
                            timeline.mock_calls.index(call.ui.esc()))
