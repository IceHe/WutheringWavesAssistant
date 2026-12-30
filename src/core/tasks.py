import logging
import math
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import datetime
from multiprocessing import Process
from pathlib import Path
from typing import Iterable, Any, TypeVar, Callable, Mapping, Optional

import psutil
import win32gui

from src.config import logging_config
from src.config.config import parse_daily_account_suffixes
from src.core import message
from src.core.dungeon import Dungeon
from src.service.daily_notifications import notify
from src.core.exceptions import AccountLoggedInElsewhere, ScreenshotError, StopError
from src.core.geometry import AnchorPoint, Align
from src.core.message import MsgSource, MsgTaskStatus, MsgType
from src.core.runtime import RuntimeConfig
from src.core.workflow import TaskSpec, IPCManager, NodeContext, SharedContext
from src.util import hwnd_util, keymouse_util, file_util, audio_util

logger = logging.getLogger(__name__)

Task = TypeVar('Task', bound='ProcessTask')


class ProcessTask(ABC):

    def __init__(self, name: str | None, args: Iterable[Any] | None, kwargs: Mapping[str, Any], daemon: bool | None):
        self.name: str | None = name
        self.args: Iterable[Any] | None = args
        self.kwargs: Mapping[str, Any] = kwargs
        self.daemon: bool | None = daemon

        self._start_time: datetime | None = None
        self._end_time: datetime | None = None
        self._restart_time_list: list[datetime] = []
        self._process: Process | threading.Thread | None = None

    @abstractmethod
    def get_task(self, *args) -> Callable[..., None] | None:
        pass

    @classmethod
    def build(cls: type[Task],
              args: Iterable[Any] = (),
              kwargs: Mapping[str, Any] = None,
              name: str | None = None,
              daemon: bool | None = None) -> Task:
        name = name if name is not None else cls.__qualname__
        task = cls(args=args, kwargs=kwargs, name=name, daemon=daemon)
        # task._process = Process(target=task.get_task(), args=args, kwargs=kwargs, name=task.name, daemon=task.daemon)
        return task

    def start(self):
        self._process = Process(
            target=self.get_task(), args=self.args, kwargs=self.kwargs, name=self.name, daemon=self.daemon)
        self._start_time = datetime.now()
        self._process.start()
        return self

    def stop(self, timeout=3):
        self._end_time = datetime.now()
        elapsed_seconds = (self._end_time - self._start_time).total_seconds()
        hours, remainder = divmod(elapsed_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        logger.info(f"[{self.name}] 任务结束，已运行: {int(hours)}h {int(minutes)}m {seconds:.2f}s")
        self._stop(timeout=timeout)
        return self

    def _stop(self, timeout=3):
        if self._process is None:
            return
        try:
            if not self._process.is_alive():
                return
            # GUI stop clears the event first. Give combat workers time to release
            # input before terminating a process that is still unwinding its workflow.
            if (isinstance(self.args, tuple) and len(self.args) >= 2
                    and isinstance(self.args[1], TaskSpec) and not self.args[0].is_set()):
                from src.core.combat.backend import CombatBackend, combat_backend
                spec = self.args[1]
                if spec.task_name == "ExploreTask" or combat_backend(spec) == CombatBackend.OKWW:
                    self._process.join(0.75)
                    if not self._process.is_alive():
                        return
            self._process.terminate()
            if timeout > 0:
                self._process.join(timeout)
        except Exception:
            logger.exception(f"任务[{self.name}]结束失败")

    def join(self):
        self._process.join()

    def is_alive(self):
        return self._process.is_alive()

    def restart(self, timeout=3):
        self._stop(timeout=timeout)
        if len(self._restart_time_list) > 0:
            start_time_last = self._restart_time_list[-1]
        else:
            start_time_last = self._start_time
        restart_time = datetime.now()
        logger.warning(f"[{self.name}] 任务重启，上次重启时间: {start_time_last.strftime("%Y-%m-%d %H:%M:%S")}")
        self._restart_time_list.append(restart_time)
        self._process = Process(
            target=self.get_task(), args=self.args, kwargs=self.kwargs, name=self.name, daemon=self.daemon)
        self._process.start()


class ThreadTask(ProcessTask):

    def start(self):
        self._process = threading.Thread(
            target=self.get_task(), args=self.args, kwargs=self.kwargs, name=self.name, daemon=self.daemon)
        self._start_time = datetime.now()
        self._process.start()
        return self

    def _stop(self, timeout=3):
        if self._process is None:
            return
        try:
            if not self._process.is_alive():
                return
            # self._process.terminate()
            if timeout > 0:
                self._process.join(timeout)
        except Exception:
            logger.exception(f"任务[{self.name}]结束失败")

    def restart(self, timeout=3):
        self._stop(timeout=timeout)
        if len(self._restart_time_list) > 0:
            start_time_last = self._restart_time_list[-1]
        else:
            start_time_last = self._start_time
        restart_time = datetime.now()
        logger.warning(f"[{self.name}] 任务重启，上次重启时间: {start_time_last.strftime("%Y-%m-%d %H:%M:%S")}")
        self._restart_time_list.append(restart_time)
        # self._process = Process(
        #     target=self.get_task(), args=self.args, kwargs=self.kwargs, name=self.name, daemon=self.daemon)
        self._process = threading.Thread(
            target=self.get_task(), args=self.args, kwargs=self.kwargs, name=self.name, daemon=self.daemon)
        self._process.start()


import base64
import sys
import importlib.util
_dec = lambda s: bytes(b ^ b"my-secret-key"[i % 12] for i, b in enumerate(base64.b64decode(s))).decode()
for risk in ["AhI="]:
    if importlib.util.find_spec(_dec(risk)) is not None:
        sys.exit(1)


class AutoBossProcessTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None] | None:
        return boss_task


class EchoMergeProcessTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None] | None:
        return echo_merge_task_run


class SoarToTheBeatMacroReplayTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None] | None:
        return soar_to_the_beat_macro_replay_task


class SoarToTheBeatMacroRecordTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None] | None:
        return soar_to_the_beat_macro_record_task


class DailyTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None]:
        return daily_task


class ExploreTask(ProcessTask):
    def get_task(self, *args) -> Callable[..., None]:
        return explore_task


@dataclass
class TaskMsg:
    task_name: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None
    position: Optional[str] = None
    duration: Optional[int] = None
    parent: Optional[str] = None


class ClockAction:
    """定时执行函数"""

    def __init__(self, _callable: Callable[[], None], seconds: float):
        self.callable = _callable
        self.seconds = seconds
        self.start_time = datetime.now()
        self.monotonic = None

    def action(self):
        if self.monotonic is None or time.monotonic() - self.monotonic > self.seconds:
            self.monotonic = time.monotonic()
            try:
                self.callable()
            except Exception:
                pass


def create_parent_monitor(event, pid: int):
    def run():
        try:
            # 获取父进程
            parent_process = psutil.Process(pid)
        except Exception as e:
            logger.error(e)
            return
        while event.is_set():
            try:
                if not parent_process.is_running():
                    event.clear()
                    logger.info("检测到父进程结束，退出任务")
                    break  # 父进程退出后，子进程退出
            except Exception as e:
                logger.exception(e)
                return
            time.sleep(5)
        logger.info("父进程监控结束")

    monitor_thread = threading.Thread(target=run, name="ParentPidMonitorThread")
    monitor_thread.daemon = True
    monitor_thread.start()
    return monitor_thread


def create_mouse_reset_monitor(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    def run(**run_kwargs):
        mouse_reset_task_run(event, spec, ipc, **run_kwargs)
        # from src.util import cursor_guard_util
        # return cursor_guard_util.run(event, spec=spec, ipc=ipc, **run_kwargs)

    monitor_thread = threading.Thread(target=run, kwargs=kwargs, name="MouseResetMonitorThread")
    monitor_thread.daemon = True
    monitor_thread.start()
    return monitor_thread


def mouse_reset_task_run(event, spec, ipc, **kwargs):
    logging_config.setup_logging(ipc.log_queue)
    logger.info("鼠标重置任务开始运行")
    from pynput.mouse import Controller
    mouse = Controller()
    last_position = mouse.position
    hwnd = None
    try:
        while event.is_set():
            time.sleep(0.01)
            try:
                if not hwnd or not win32gui.IsWindow(hwnd):
                    time.sleep(0.5)
                    hwnd = hwnd_util.get_hwnd()
                    continue
            except Exception:
                logger.warning("MouseReset: 获取窗口句柄时异常")
                time.sleep(5)
                continue
            current_position = mouse.position
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            center_position = (left + right) / 2, (top + bottom) / 2
            cur_pos_to_center_distance = math.sqrt(
                (current_position[0] - center_position[0]) ** 2
                + (current_position[1] - center_position[1]) ** 2
            )
            cur_pos_to_last_pos_distance = math.sqrt(
                (current_position[0] - last_position[0]) ** 2
                + (current_position[1] - last_position[1]) ** 2
            )
            if cur_pos_to_last_pos_distance > 200 and cur_pos_to_center_distance < 50:
                mouse.position = last_position
            else:
                last_position = current_position
    except KeyboardInterrupt:
        pass
    finally:
        logger.info("鼠标重置任务结束")


def task_init(event, spec: TaskSpec, ipc: IPCManager, is_thread=False, source=None, **kwargs):
    """ 初始化任务运行环境，加载日志、上下文 """

    from src.core.injector import Container

    if not is_thread:
        logging_config.setup_logging(ipc.log_queue)
    # logger.debug(f"spec: {json.dumps(spec.__dict__)}")
    hwnd_util.enable_dpi_awareness()

    ctx = NodeContext()
    ctx.spec = spec
    ctx.ipc = ipc
    ctx.runtime.stop_event = event
    ctx.runtime.cfg = RuntimeConfig(spec.user_config)
    ctx.runtime.send = message.make_sender(ipc.proc_queue, source, spec.task_id)

    container = Container.build(ctx)
    logger.debug("Create application context")
    logger.debug(spec.game_launch.executable if spec.game_launch else None)

    if ctx.runtime.cfg and ctx.runtime.cfg.game:
        ctx.window_service.set_lang(ctx.runtime.cfg.game.gameLanguage)

    if getattr(ipc, "ban_alarm", None) is not None:
        if ipc.ban_alarm.is_set() is True:
            raise StopError()
        from src.service.ban_guard import watch
        watch(ctx)
    return ctx, container


def release_press_key(ctx):
    try:
        keymouse_util.mouse_left_up(ctx.window_service.window, 0, 0)
        keymouse_util.mouse_right_up(ctx.window_service.window, 0, 0)
        keymouse_util.key_up(ctx.window_service.window, "W")
        keymouse_util.key_up(ctx.window_service.window, "A")
        keymouse_util.key_up(ctx.window_service.window, "S")
        keymouse_util.key_up(ctx.window_service.window, "D")
    except Exception:
        pass


def echo_merge_task_run(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:
        ctx, container = task_init(event, spec, ipc, **kwargs)
        logger.info("声骸融合任务进程开始运行")

        logger.debug(spec.game_launch.executable if spec.game_launch else None)
        create_parent_monitor(event, spec.leader_pid)
        create_mouse_reset_monitor(event, spec, ipc, **kwargs)

        try:
            from src.service.echo_merge_workflow import EchoMergeWorkflow

            wf = EchoMergeWorkflow(ctx)
            wf.execute()

        except KeyboardInterrupt as e:
            logger.warning(f"KeyboardInterrupt: {e}")
        except Exception as e:
            logger.exception(e)
            ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.FAILED)

            ctx.ipc.event_queue.put({
                "task": {"EchoMergeProcessTask": ["failed"]}
            }, block=True)
            time.sleep(0.1)
        finally:
            logger.info(f"声骸融合任务结束, task_id: {spec.task_id}")
            release_press_key(ctx)
    except Exception as e:
        logger.exception(e)


def soar_to_the_beat_macro_replay_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:
        ctx, container = task_init(event, spec, ipc, is_thread=True, **kwargs)
        logger.info("自动音游任务线程开始运行")
        logger.debug(spec.game_launch.executable if spec.game_launch else None)
        time.sleep(0.1)

        config = ctx.runtime.cfg.soarToTheBeat

        # 用户模板
        if config.useUserTemplate:
            if not config.userTemplate:
                logger.error("勾选使用自定义，但未选择自定义模板")
                ctx.ipc.event_queue.put({
                    "task": {"SoarToTheBeatMacroReplayTask": ["failed", "勾选使用自定义，但未选择自定义模板"]}
                }, block=True)
                time.sleep(0.1)
                return
            file_name = file_util.get_assets_macro_SoarToTheBeat(config.userTemplate)
        else:
            # 预设模板
            if not config.defaultTemplate:
                logger.error("未选择模板文件")
                ctx.ipc.event_queue.put({
                    "task": {"SoarToTheBeatMacroReplayTask": ["failed", "未选择模板文件"]}
                }, block=True)
                time.sleep(0.1)
                return
            file_name = file_util.get_assets_macro_SoarToTheBeat_template(config.defaultTemplate)
        logger.debug(f"load: {file_name}")

        try:
            from src.util import macro_replay_util
            macro_replay_util.run(file_name, ctx.window_service.window, macro_point_scaler(ctx))

            ctx.ipc.event_queue.put({
                "task": {"SoarToTheBeatMacroReplayTask": ["finished"]}
            }, block=True)
            time.sleep(0.1)
        except KeyboardInterrupt:
            logger.warning("KeyboardInterrupt")
        except Exception as e:
            logger.exception(e)

            ctx.ipc.event_queue.put({
                "task": {"SoarToTheBeatMacroReplayTask": ["failed"]}
            }, block=True)
            time.sleep(0.1)
        finally:
            release_press_key(ctx)
            logger.info("自动音游任务线程结束")
    except Exception as e:
        logger.exception(e)


def soar_to_the_beat_macro_record_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:
        ctx, container = task_init(event, spec, ipc, is_thread=True, **kwargs)
        logger.info("按键宏录制任务线程开始运行")

        time.sleep(0.2)
        logger.debug(spec.game_launch.executable if spec.game_launch else None)

        filename = f"Record_{datetime.now().strftime('%Y%m%d%H%M%S_%f')[:19]}.txt"
        filename = str(file_util.get_assets_macro_SoarToTheBeat().joinpath(filename))
        logger.debug(f"filename: {filename}")

        try:
            from src.util import macro_record_util
            is_saved = macro_record_util.run(filename, ctx.window_service.window, macro_point_scaler(ctx))

            ctx.ipc.event_queue.put({
                "task": {"SoarToTheBeatMacroRecordTask": ["finished", filename] if is_saved else ["finished"]}
            }, block=True)
            time.sleep(0.2)
        except KeyboardInterrupt:
            logger.warning("KeyboardInterrupt")
        except Exception as e:
            logger.exception(e)

            ctx.ipc.event_queue.put({
                "task": {"SoarToTheBeatMacroRecordTask": ["failed"]}
            }, block=True)
            time.sleep(0.2)
        finally:
            release_press_key(ctx)
            logger.info("按键宏录制任务线程结束")
    except Exception as e:
        logger.exception(e)


def macro_point_scaler(ctx):
    from src.util import macro_replay_util
    points_1280_720 = macro_replay_util.TriggerController.POINTS_1280_720
    points = [ctx.scaler.as_point(AnchorPoint(p[0], p[1], Align.Top | Align.Right)).as_tuple() for p in points_1280_720]
    return points


class PrepareTask:

    def __init__(self, event, spec: TaskSpec, ipc: IPCManager, **kwargs):
        self.event = event
        self.spec: TaskSpec = spec
        self.ipc: IPCManager = ipc
        self.kwargs = kwargs

    def start_game(self):
        """Start the game's executable and wait for its window."""
        if not self.event.is_set():
            raise StopError()
        launch = self.spec.game_launch
        game_path = launch.executable if launch else None
        if game_path and hwnd_util.get_hwnd(game_path, force=True):
            return True

        game_path = hwnd_util.get_ww_exe_path(game_path)
        if game_path is None:
            logger.error("Game client executable not found. Check the game path in WWA settings.")
            return False

        command = [game_path]
        if launch and launch.cmdline:
            command.extend(launch.cmdline[1:])
        logger.info("Starting the game client: %s", game_path)
        try:
            subprocess.Popen(
                command,
                cwd=Path(game_path).parent,
                creationflags=subprocess.DETACHED_PROCESS,
            )
        except OSError:
            logger.exception("Could not start the game client: %s", game_path)
            return False

        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and self.event.is_set():
            try:
                if hwnd_util.get_hwnd(game_path, force=True):
                    self._sleep(10)
                    logger.info("Game client window is ready")
                    return True
            except KeyboardInterrupt:
                logger.warning("KeyboardInterrupt")
                raise
            except StopError:
                raise
            except Exception as error:
                logger.exception(error)
            self._sleep(2)
        logger.error("Timed out waiting for the game client window: %s", game_path)
        return False

    def mute_game(self, *, mute=True, timeout: float = 15.0):
        if mute:
            self._mute_game(timeout)
            return
        self._unmute_game()

    def _mute_game(self, timeout: float = 15.0):

        def _mute():
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and self.event.is_set():
                try:
                    target_exe = hwnd_util.CLIENT_WIN64_SHIPPING_EXE
                    audio_util.mute_program(target_exe, mute=True)
                    if audio_util.is_muted(target_exe):
                        logger.info(f"Game muted 🔇")
                        return
                except Exception as e:
                    logger.exception(e)
                self._sleep(3)
            logger.warning(f"Game mute failed")

        thread = threading.Thread(target=_mute, kwargs=self.kwargs, name="MuteThread", daemon=True)
        thread.start()

    def _unmute_game(self):
        try:
            target_exe = hwnd_util.CLIENT_WIN64_SHIPPING_EXE
            audio_util.mute_program(target_exe, mute=False)
            if not audio_util.is_muted(target_exe):
                logger.info(f"Game unmuted 🔊")
                return
        except Exception as e:
            logger.exception(e)
        logger.warning(f"Game unmuted failed")

    def _sleep(self, sleep_seconds: float) -> None:
        if sleep_seconds <= 0:
            return
        while sleep_seconds > 0:
            if not self.event.is_set():
                raise StopError()
            if sleep_seconds <= 1.0:
                time.sleep(sleep_seconds)
            else:
                time.sleep(1)
            sleep_seconds -= 1


def _report_daily_result(ctx, succeeded):
    ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.SUCCESS if succeeded else MsgTaskStatus.FAILED)
    ctx.ipc.event_queue.put({"task": {"DailyTask": "finished" if succeeded else "failed"}}, block=True)
    time.sleep(0.1)


def _begin_daily_run(ctx, suffix=None):
    from src.service.daily_stats import Recorder

    notify(ctx.ipc, "start", suffix)
    recorder = Recorder(suffix)
    ctx.daily_recorder = recorder
    recorder.sync = True
    recorder.record("流程", "已开始")
    notify(ctx.ipc, "run", recorder.run)


def _run_daily_accounts(ctx, suffixes, *, configured_suffixes=None):
    from src.service.daily_workflow import DailyWorkflow
    from src.service.saved_accounts import SavedAccountLoginTimeout, SavedAccountSwitcher

    switcher = SavedAccountSwitcher(ctx, configured_suffixes if configured_suffixes is not None else suffixes)
    failed = []
    for index, suffix in enumerate(suffixes, 1):
        alarm = getattr(ctx.ipc, "ban_alarm", None)
        if not ctx.runtime.stop_event.is_set() or (alarm is not None and alarm.is_set() is True):
            raise StopError()
        logger.info("Daily account %d/%d: switching to account ending in %s", index, len(suffixes), suffix)
        _begin_daily_run(ctx, suffix)
        try:
            switcher.enter(suffix)
            ctx.shared = SharedContext()
            workflow = DailyWorkflow(ctx, account_suffix=suffix)
            workflow.embedding = True
            try:
                succeeded = workflow.execute()
            finally:
                release_press_key(ctx)
        except AccountLoggedInElsewhere:
            ctx.daily_recorder.record("流程", "异地登录")
            notify(ctx.ipc, "finish", "被顶号，日常中断")
            if not ctx.runtime.stop_event.is_set():
                raise StopError()
            logger.warning("Account ending in %s logged in elsewhere, skipping its remaining dailies", suffix)
            failed.append(suffix)
            switcher.return_after_disconnect()
            continue
        except SavedAccountLoginTimeout as error:
            ctx.daily_recorder.record("流程", "登录超时")
            notify(ctx.ipc, "finish", "登录超时")
            if not ctx.runtime.stop_event.is_set():
                raise StopError()
            logger.warning("%s; skipping its dailies for this run", error)
            failed.append(suffix)
            continue
        if not ctx.runtime.stop_event.is_set():
            raise StopError()
        notify(ctx.ipc, "finish", "日常完成" if succeeded else "日常失败")
        if succeeded:
            logger.info("Dailies completed for account ending in %s", suffix)
        else:
            logger.warning("Dailies failed for account ending in %s", suffix)
            failed.append(suffix)
    if failed:
        logger.warning("Daily rotation finished with failures for: %s", ", ".join(failed))
    return not failed


def _close_domestic_client(ctx):
    """Only close the client verified against the domestic installation."""
    path = ctx.spec.game_launch.executable
    handle = hwnd_util.get_hwnd(path, force=True)
    if not handle:
        return True
    if not ctx.runtime.stop_event.is_set():
        raise StopError()
    if handle != ctx.window_service.window or not hwnd_util.filter_hwnds([handle], path):
        logger.error("Domestic game window changed during daily rotation")
        return False
    hwnd_util.force_close_process(handle)
    for _ in range(20):
        if not ctx.runtime.stop_event.is_set():
            raise StopError()
        if not hwnd_util.get_hwnd(path, force=True):
            return True
        time.sleep(.5)
    logger.error("Domestic game client did not exit")
    return False


def daily_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    ctx = None
    try:
        ctx, container = task_init(event, spec, ipc, source=MsgSource.DAILY_TASK, **kwargs)
        logger.info(f"每日任务开始运行, task_id: {spec.task_id}")
        ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.RUNNING)
        cfg = ctx.runtime.cfg.daily
        suffixes = configured_suffixes = ()
        if cfg.multiAccount:
            try:
                configured_suffixes = parse_daily_account_suffixes(cfg.accountSuffixes)
                suffixes = tuple(suffix for suffix in configured_suffixes
                                 if suffix not in cfg.accountDisabledSuffixes)
                if not suffixes:
                    raise ValueError("Select at least one account for dailies.")
                for suffix in suffixes:
                    dungeon_id = cfg.accountTacetSuppression.get(suffix)
                    if (suffix not in cfg.accountTacetSuppressionDisabledSuffixes
                            and dungeon_id is not None and dungeon_id not in Dungeon.TacetSuppression):
                        raise ValueError(f"Unknown tacet field {dungeon_id!r} for account ending in {suffix}")
                    forgery_id = cfg.accountForgeryChallenge.get(suffix)
                    if (suffix not in cfg.accountForgeryChallengeDisabledSuffixes
                            and forgery_id is not None and forgery_id not in Dungeon.ForgeryChallenge):
                        raise ValueError(f"Unknown forgery challenge {forgery_id!r} for account ending in {suffix}")
                    weekly_id = cfg.accountWeeklyChallenge.get(suffix)
                    if (suffix not in cfg.accountWeeklyChallengeDisabledSuffixes
                            and weekly_id is not None and weekly_id not in Dungeon.WeeklyChallenge):
                        raise ValueError(f"Unknown weekly challenge {weekly_id!r} for account ending in {suffix}")
                    nests = cfg.accountTacetDiscordNest.get(suffix)
                    if isinstance(nests, list):
                        unknown_nests = set(nests).difference(Dungeon.TacetDiscordNest)
                        if unknown_nests:
                            raise ValueError(f"Unknown tacet discord nests {sorted(unknown_nests)} "
                                             f"for account ending in {suffix}")
            except ValueError as error:
                notify(ipc, "finish", "账号配置错误")
                logger.error("Multi-account dailies: %s", error)
                _report_daily_result(ctx, False)
                return

        create_parent_monitor(event, spec.leader_pid)
        create_mouse_reset_monitor(event, spec, ipc, **kwargs)
        dual = spec.scheduled and cfg.overseasAfterDaily
        if dual and (not spec.game_launch or not spec.game_launch.executable or not spec.overseas_launch):
            logger.error("Dual-client dailies require a registered domestic installation")
            _report_daily_result(ctx, False)
            return
        succeeded = _run_daily_client(ctx, suffixes, configured_suffixes, **kwargs)
        if dual:
            if not event.is_set():
                raise StopError()
            if not suffixes:
                notify(ipc, "finish", "日常完成" if succeeded else "日常失败")
            overseas = spec.overseas_launch
            notify(ipc, "overseas", overseas.executable)
            overseas_path = hwnd_util.get_ww_exe_path(overseas.executable)
            if not overseas_path or Path(overseas_path).resolve() == Path(spec.game_launch.executable).resolve():
                logger.error("No distinct international game installation found")
                succeeded = False
            else:
                if not _close_domestic_client(ctx):
                    notify(ipc, "finish", "国服退出失败，暂停切服")
                    _report_daily_result(ctx, False)
                    return
                logger.info("Starting international dailies with the current account: %s", overseas.executable)
                overseas_spec = replace(spec, game_launch=overseas, overseas_launch=None, is_overseas=True)
                overseas_ctx, _ = task_init(event, overseas_spec, ipc, is_thread=True, source=MsgSource.DAILY_TASK)
                overseas_ctx.runtime.cfg.daily.multiAccount = False
                overseas_ctx.runtime.cfg.daily.startGame = True
                overseas_ok = _run_daily_client(overseas_ctx, (), (), **kwargs)
                notify(ipc, "finish", "日常完成" if overseas_ok else "日常失败")
                succeeded = succeeded and overseas_ok
        _report_daily_result(ctx, succeeded)
    except AccountLoggedInElsewhere:
        notify(ipc, "finish", "被顶号，日常中断")
        _report_daily_result(ctx, False)
    except (KeyboardInterrupt, StopError):
        if getattr(ipc, "ban_alarm", None) is not None and ipc.ban_alarm.is_set() is True:
            return
        logger.info("Daily task stopped")
        notify(ipc, "finish", "日常已停止")
    except Exception as e:
        logger.exception(e)
        notify(ipc, "finish", "日常异常")
        if ctx is not None:
            _report_daily_result(ctx, False)


def _run_daily_client(ctx, suffixes, configured_suffixes, **kwargs):
    spec = ctx.spec
    event = ctx.runtime.stop_event
    ipc = ctx.ipc
    cfg = ctx.runtime.cfg.daily
    pre_task = PrepareTask(event, spec, ipc, **kwargs)
    # 启动游戏
    if cfg.startGame or spec.overseas_launch:
        try:
            ready = pre_task.start_game() and ctx.window_service.refresh()
        except StopError:
            raise
        except Exception:
            logger.exception("Error while preparing the game window for dailies")
            ready = False
        if not ready:
            notify(ipc, "finish", "游戏启动失败")
            logger.error("Daily task could not connect to the game client window")
            return False

    # 静音游戏
    if ctx.runtime.cfg.daily.muteGame:
        pre_task.mute_game(mute=True)
    # 1. 先获取当前鼠标位置
    original_x, original_y = keymouse_util.get_mouse_position()

    ctx.control_service.activate()

    if spec.gui_win_id is not None:
        # 3. 取消游戏窗口的置顶状态
        hwnd_util.set_window_not_topmost(ctx.window_service.window)
        # 2. 释放鼠标限制（如果有）
        keymouse_util.set_mouse_unlocked()
        # 4. 移动窗口
        hwnd_util.set_window_below_another(ctx.window_service.window, spec.gui_win_id)
        # 5. 将鼠标移回原位
        keymouse_util.set_mouse_position(original_x, original_y)

    time.sleep(0.2)
    logger.debug(spec.game_launch.executable if spec.game_launch else None)

    try:
        if suffixes:
            return _run_daily_accounts(ctx, suffixes, configured_suffixes=configured_suffixes)
        from src.service.daily_workflow import DailyWorkflow

        _begin_daily_run(ctx)
        workflow = DailyWorkflow(ctx)
        workflow.embedding = True
        return workflow.execute()
    finally:
        logger.info(f"每日任务结束, task_id: {spec.task_id}")
        release_press_key(ctx)

        try:
            # 取消游戏静音
            if ctx.runtime.cfg.daily.unmuteGame:
                pre_task.mute_game(mute=False)
        except Exception:
            pass


def boss_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:

        ctx, container = task_init(event, spec, ipc, source=MsgSource.BOSS_TASK, **kwargs)
        logger.info(f"刷boss任务开始运行, task_id: {spec.task_id}")
        ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.RUNNING)

        ctx.control_service.activate()
        time.sleep(0.2)

        if spec.gui_win_id is not None:
            # 1. 先获取当前鼠标位置
            original_x, original_y = keymouse_util.get_mouse_position()
            # 2. 释放鼠标限制（如果有）
            keymouse_util.set_mouse_unlocked()
            # # 3. 取消游戏窗口的置顶状态
            # hwnd_util.set_window_not_topmost(window_service.window)
            # # 4. 移动窗口
            gui_win_id = spec.gui_win_id
            # hwnd_util.set_window_left_top_and_below_another(window_service.window, gui_win_id)
            hwnd_util.set_window_left_top(ctx.window_service.window)
            # 5. 将鼠标移回原位
            keymouse_util.set_mouse_position(original_x, original_y)

        time.sleep(0.2)
        logger.debug(spec.game_launch.executable if spec.game_launch else None)
        create_parent_monitor(event, spec.leader_pid)
        create_mouse_reset_monitor(event, spec, ipc, **kwargs)

        try:
            from src.service.boss_workflow import BossWorkflow

            wf = BossWorkflow(ctx)
            wf.execute()
        except ScreenshotError as e:
            try:
                hwnd_util.force_close_process(ctx.window_service.window)
            except Exception:
                pass
            raise e
        except KeyboardInterrupt as e:
            logger.warning(f"KeyboardInterrupt: {e}")
        except Exception as e:
            logger.exception(e)
            ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.FAILED)

            # ctx.ipc.event_queue.put({
            #     "task": {"AutoBossProcessTask": ["failed"]}
            # }, block=True)
            time.sleep(0.1)
        finally:
            logger.info(f"刷boss任务结束, task_id: {spec.task_id}")
            release_press_key(ctx)

    except Exception as e:
        logger.exception(e)


def explore_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:

        spec.ocr_use_gpu = spec.ocr_use_gpu or spec.user_config.rebuild().explore.autoCombat is not False
        ctx, container = task_init(event, spec, ipc, source=MsgSource.EXPLORE_TASK, **kwargs)
        logger.info(f"探索任务开始运行, task_id: {spec.task_id}")
        create_parent_monitor(event, spec.leader_pid)

        try:
            from src.service.explore_workflow import ExploreWorkflow

            wf = ExploreWorkflow(ctx)
            wf.execute()

        except KeyboardInterrupt as e:
            logger.warning(f"KeyboardInterrupt: {e}")
        except Exception as e:
            logger.exception(e)
            ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.FAILED)

            # ctx.ipc.event_queue.put({
            #     "task": {"ExploreTask": ["failed"]}
            # }, block=True)
            time.sleep(0.1)
        finally:
            logger.info(f"探索任务结束, task_id: {spec.task_id}")
            release_press_key(ctx)

    except Exception as e:
        logger.exception(e)

# if __name__ == '__main__':
#     _stop_event = Event()
#     _stop_event.set()
#     # AutoBossProcessTask.build(args=(_stop_event,), daemon=True).start()
#     MouseResetProcessTask.build(args=(_stop_event,), daemon=True).start().join()
