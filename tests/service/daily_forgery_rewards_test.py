import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.core.geometry import TextBox
from src.core.i18n import I18nText, I18nTr, Language
from src.core.task import TaskStatus
from src.service import daily_workflow


class AccountForgeryRewardsTest(unittest.TestCase):
    def run_forgery(self, guidebook_reads, reward_reads, *, outcome="claimed", double_only=False, strict=False, suffix="6663"):
        local = daily_workflow.TaskLocal(suffix)
        local.stats = self.stats = Mock()
        local.account_forgery_id = I18nText.WingfallChasm
        local.forgery_double_only = double_only or strict
        local.daily_double_only = strict
        dungeon = local.wingfallChasmFSM
        for challenge in local.forgeryChallengeFSM.children:
            challenge.set_enabled(challenge is dungeon)
        tr = I18nTr(Language.ZH)
        ctx = SimpleNamespace(tr=tr, scaler=Mock(), control_service=Mock(), img_service=Mock())
        ui = Mock()
        for method in ("activate", "esc", "sleep", "snapshot", "pick_up"):
            getattr(ui, method).return_value = ui
        ui.wait.return_value.until.side_effect = lambda check: check()
        claims = []
        state = None
        box = TextBox(400, 120, 500, 140, "test", 1.0)
        visible = {
            str(tr(I18nText.SortByWeaponType)): True,
            str(tr(dungeon.name)): [box],
            str(tr([I18nText.Challenge, I18nText.Go])): [box],
            str(tr(I18nText.Match)): True,
            str(tr(I18nText.StartChallenge)): True,
            str(tr(I18nText.ForgeryChallengeComplete)): True,
            str(tr(I18nText.ForgeryClaim)): True,
        }
        claim_texts = (tr(I18nText.ForgeryClaimX2), tr(I18nText.ForgeryClaim))

        def click_text(query, *args, **kwargs):
            nonlocal state
            if query in claim_texts:
                claims.append(claim_texts.index(query))
                state = outcome
                return outcome != "missing"
            if query in (tr(I18nText.ForgeryExit), tr(I18nText.WeeklyCancel)):
                state = None
            return True

        def search(query, *args):
            if query in (tr(I18nText.ForgeryExit), tr(I18nText.ForgeryRestart)):
                return state == "claimed"
            if query == tr(I18nText.ReplenishWaveplate):
                return state == "replenish"
            return visible.get(str(query))

        ui.click_text.side_effect = click_text
        ui.search.side_effect = search
        combat = Mock()
        with (
            patch.object(daily_workflow, "UIOp", return_value=ui),
            patch.object(daily_workflow, "RoiEx"),
            patch.object(daily_workflow.Slider, "points", return_value=[object()]),
            patch.object(daily_workflow, "query_waveplate_guidebook",
                         side_effect=[(waveplates, 0) for waveplates in guidebook_reads]),
            patch.object(daily_workflow, "query_waveplate_claim_rewards",
                         side_effect=[(waveplates, 0) for waveplates in reward_reads]),
            patch.object(daily_workflow, "move_and_scan_dialogue", return_value=True),
            patch.object(daily_workflow, "create_combat_system", return_value=combat),
        ):
            for _ in range(3):
                daily_workflow.doForgeryChallenge(ctx, local)
        return dungeon.status, claims, combat, ui, tr

    def test_double_only_spends_full_batches_of_80(self):
        for initial in (79, 80, 119, 120, 160, 240):
            reads = list(range(initial, 79, -80))
            status, claims, _, _, _ = self.run_forgery(reads or [initial], reads, double_only=True)
            self.assertEqual(status, TaskStatus.COMPLETED)
            self.assertEqual(claims, [0] * (initial // 80))

    def test_strict_rechecks_guidebook(self):
        for suffix in (None, "6663"):
            for balance in (79, None, 80):
                reads = [240, balance, 0]
                status, claims, _, _, _ = self.run_forgery(reads, [240, 80], strict=True, suffix=suffix)
                self.assertEqual(claims, [0, 0] if balance == 80 else [0])
                self.assertEqual(status, TaskStatus.FAILED if balance is None else TaskStatus.COMPLETED)

    def test_skips_below_120_without_fighting(self):
        status, claims, combat, _, _ = self.run_forgery([119], [])
        self.assertEqual(status, TaskStatus.COMPLETED)
        self.assertEqual(claims, [])
        combat.start.assert_not_called()

    def test_claims_double_then_single_even_when_there_is_spare_waveplate(self):
        for initial in (120, 240):
            with self.subTest(initial=initial):
                waveplates = [initial, initial - 80]
                status, claims, combat, _, _ = self.run_forgery(waveplates, waveplates)
                self.assertEqual(status, TaskStatus.COMPLETED)
                self.assertEqual(claims, [0, 1])
                rewards = [c.args[2:] for c in self.stats.record.call_args_list if c.args[0] == "凝素领域"]
                self.assertEqual(rewards, [(80, initial - 80), (40, initial - 120)])
                self.assertEqual(combat.start.call_count, 2)

    def test_checks_latest_waveplates_at_each_claim(self):
        for guidebook_reads, reward_reads, expected in (([120], [119], []), ([120, 40], [120, 39], [0])):
            with self.subTest(reward_reads=reward_reads):
                status, claims, _, _, _ = self.run_forgery(guidebook_reads, reward_reads)
                self.assertEqual(status, TaskStatus.FAILED)
                self.assertEqual(claims, expected)

    def test_guidebook_retry_after_double_resumes_with_single(self):
        status, claims, combat, _, _ = self.run_forgery([120, None, 40], [120, 40])
        self.assertEqual(status, TaskStatus.COMPLETED)
        self.assertEqual(claims, [0, 1])
        self.assertEqual(combat.start.call_count, 2)

    def test_stops_without_a_second_claim_when_double_is_unconfirmed(self):
        for outcome in ("missing", "unconfirmed", "replenish"):
            with self.subTest(outcome=outcome):
                status, claims, combat, ui, tr = self.run_forgery([120], [120], outcome=outcome)
                self.assertEqual(status, TaskStatus.FAILED)
                self.assertEqual(claims, [0])
                combat.start.assert_called_once()
                self.assertFalse(any(c.args[0] == "凝素领域" for c in self.stats.record.call_args_list))
                if outcome == "replenish":
                    ui.click_text.assert_any_call(tr(I18nText.WeeklyCancel), delay=0.2)
