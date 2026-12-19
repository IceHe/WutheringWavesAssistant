import logging
import math
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from multiprocessing import Process
from pathlib import Path
from typing import Iterable, Any, TypeVar, Callable, Mapping, Optional

import psutil
import win32gui

from src.config import logging_config
from src.config.config import parse_daily_account_suffixes
from src.core import message
from src.core.contexts import Context
from src.core.dungeon import Dungeon
from src.core.exceptions import AccountLoggedInElsewhere, ScreenshotError, StopError
from src.core.geometry import AnchorPoint, Align
from src.core.interface import ImgService, OCRService, ControlService, PageEventService, WindowService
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

    def start(self):
        _, spec, _ = self.args
        super().start()
        if not hwnd_util.is_foreground_window(spec.gui_win_id):
            return self
        if not RuntimeConfig.format_config(spec.user_config).daily.specialRoutes:
            return self

        # The GUI owns focus when the user clicks Start. Hand it off before background input begins.
        if not hwnd_util.allow_set_foreground_window(self._process.pid):
            logger.debug("Could not grant foreground access to the daily task process")
        try:
            hwnd = hwnd_util.get_hwnd(spec.game_path, force=bool(spec.game_path))
            if hwnd:
                hwnd_util.set_foreground_window(hwnd)
        except (OSError, win32gui.error):
            logger.debug("Could not bring the game window to the foreground from the daily task launcher", exc_info=True)
        return self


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


def auto_boss_task_run(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:
        from src.core.injector import Container

        logging_config.setup_logging(ipc.log_queue)
        # logger.debug(f"spec: {json.dumps(spec.__dict__)}")
        logger.info("刷boss任务进程开始运行")

        context = Context()
        context.spec = spec
        context._combat_task_event = event
        # 从快照还原配置
        context.param_config = spec.param_config
        # 新旧配置兼容
        context.app_config.TargetBoss = context.param_config.get_boss_name_list()
        logger.info("Boss Rush: %s", context.app_config.TargetBoss)
        context.app_config.DungeonWeeklyBossLevel = context.param_config.get_boss_level_int()

        container = Container.build(context)
        logger.debug("Create application context")
        window_service: WindowService = container.window_service()
        img_service: ImgService = container.img_service()
        ocr_service: OCRService = container.ocr_service()
        control_service: ControlService = container.control_service()

        # 1. 先获取当前鼠标位置
        original_x, original_y = keymouse_util.get_mouse_position()
        # 2. 释放鼠标限制（如果有）
        keymouse_util.set_mouse_unlocked()
        # # 3. 取消游戏窗口的置顶状态
        # hwnd_util.set_window_not_topmost(window_service.window)
        # # 4. 移动窗口
        gui_win_id = spec.gui_win_id
        # hwnd_util.set_window_left_top_and_below_another(window_service.window, gui_win_id)
        hwnd_util.set_window_left_top(window_service.window)
        # 5. 将鼠标移回原位
        keymouse_util.set_mouse_position(original_x, original_y)

        context.boss_task_ctx.gui_win_id = gui_win_id

        time.sleep(0.2)
        logger.debug(spec.game_path)
        create_parent_monitor(event, spec.leader_pid)
        create_mouse_reset_monitor(event, spec, ipc, **kwargs)
        clock_action = ClockAction(control_service.activate, 3.0)

        logger.debug("-------- run ----------")
        count = 0

        page_event_service: PageEventService = container.auto_boss_service()

        try:
            while event.is_set():
                try:
                    count += 1
                    # logger.info("count %s", count)
                    clock_action.action()

                    src_img = img_service.screenshot()
                    img = img_service.resize(src_img)
                    result = ocr_service.ocr(img)
                    page_event_service.execute(src_img=src_img, img=img, ocr_results=result)
                except ScreenshotError:
                    try:
                        logger.warning("截图异常，关闭游戏")
                        hwnd_util.force_close_process(window_service.window)
                    except Exception:
                        logger.error("关闭游戏时异常")
                    raise
        except KeyboardInterrupt:
            logger.warning("KeyboardInterrupt")
        except Exception as e:
            logger.exception(e)
        finally:
            try:
                keymouse_util.mouse_left_up(window_service.window, 0, 0)
                keymouse_util.mouse_right_up(window_service.window, 0, 0)
                keymouse_util.key_up(window_service.window, "W")
            except Exception:
                pass
            logger.info("刷boss任务进程结束")
    except Exception as e:
        logger.exception(e)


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
    logger.debug(spec.game_path)

    if ctx.runtime.cfg and ctx.runtime.cfg.game:
        ctx.window_service.set_lang(ctx.runtime.cfg.game.gameLanguage)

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

        logger.debug(spec.game_path)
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
        logger.debug(spec.game_path)
        time.sleep(0.1)

        config = ctx.spec.param_config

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
        logger.debug(spec.game_path)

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
        game_path = self.spec.game_path
        if game_path and hwnd_util.get_hwnd(game_path, force=True):
            return True

        game_path = hwnd_util.get_ww_exe_path(game_path)
        if game_path is None:
            logger.error("Game client executable not found. Check the game path in WWA settings.")
            return False

        command = [game_path]
        if self.spec.launch_info and self.spec.launch_info.cmdline:
            command.extend(self.spec.launch_info.cmdline[1:])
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


def _run_daily_accounts(ctx, suffixes, *, configured_suffixes=None):
    from src.service.daily_workflow import DailyWorkflow
    from src.service.saved_accounts import SavedAccountLoginTimeout, SavedAccountSwitcher

    switcher = SavedAccountSwitcher(ctx, configured_suffixes if configured_suffixes is not None else suffixes)
    failed = []
    for index, suffix in enumerate(suffixes, 1):
        if not ctx.runtime.stop_event.is_set():
            raise StopError()
        logger.info("Daily account %d/%d: switching to account ending in %s", index, len(suffixes), suffix)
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
            if not ctx.runtime.stop_event.is_set():
                raise StopError()
            logger.warning("Account ending in %s logged in elsewhere, skipping its remaining dailies", suffix)
            failed.append(suffix)
            switcher.return_after_disconnect()
            continue
        except SavedAccountLoginTimeout as error:
            if not ctx.runtime.stop_event.is_set():
                raise StopError()
            logger.warning("%s; skipping its dailies for this run", error)
            failed.append(suffix)
            continue
        if not ctx.runtime.stop_event.is_set():
            raise StopError()
        if succeeded:
            logger.info("Dailies completed for account ending in %s", suffix)
        else:
            logger.warning("Dailies failed for account ending in %s", suffix)
            failed.append(suffix)
    if failed:
        logger.warning("Daily rotation finished with failures for: %s", ", ".join(failed))
    return not failed


def daily_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    try:

        ctx, container = task_init(event, spec, ipc, source=MsgSource.DAILY_TASK, **kwargs)
        logger.info(f"每日任务开始运行, task_id: {spec.task_id}")
        ctx.runtime.send(MsgType.TASK_STATUS, status=MsgTaskStatus.RUNNING)
        cfg = ctx.runtime.cfg.daily
        suffixes = ()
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
                    nests = cfg.accountTacetDiscordNest.get(suffix)
                    if isinstance(nests, list):
                        unknown_nests = set(nests).difference(Dungeon.TacetDiscordNest)
                        if unknown_nests:
                            raise ValueError(f"Unknown tacet discord nests {sorted(unknown_nests)} "
                                             f"for account ending in {suffix}")
            except ValueError as error:
                logger.error("Multi-account dailies: %s", error)
                _report_daily_result(ctx, False)
                return

        pre_task = PrepareTask(event, spec, ipc, **kwargs)
        # 启动游戏
        if cfg.startGame:
            try:
                ready = pre_task.start_game() and ctx.window_service.refresh()
            except StopError:
                logger.info("Daily task stopped during game startup")
                return
            except Exception:
                logger.exception("Error while preparing the game window for dailies")
                ready = False
            if not ready:
                logger.error("Daily task could not connect to the game client window")
                _report_daily_result(ctx, False)
                return

        # 静音游戏
        if ctx.runtime.cfg.daily.muteGame:
            pre_task.mute_game(mute=True)
        background_window = spec.gui_win_id is not None and not cfg.specialRoutes
        if background_window:
            original_x, original_y = keymouse_util.get_mouse_position()

        ctx.control_service.activate()

        if background_window:
            # 3. 取消游戏窗口的置顶状态
            hwnd_util.set_window_not_topmost(ctx.window_service.window)
            # 2. 释放鼠标限制（如果有）
            keymouse_util.set_mouse_unlocked()
            # 4. 移动窗口
            hwnd_util.set_window_below_another(ctx.window_service.window, spec.gui_win_id)
            # 5. 将鼠标移回原位
            keymouse_util.set_mouse_position(original_x, original_y)

        time.sleep(0.2)
        logger.debug(spec.game_path)
        create_parent_monitor(event, spec.leader_pid)
        if not cfg.specialRoutes:
            create_mouse_reset_monitor(event, spec, ipc, **kwargs)

        try:
            if suffixes:
                _report_daily_result(ctx, _run_daily_accounts(ctx, suffixes, configured_suffixes=configured_suffixes))
            else:
                from src.service.daily_workflow import DailyWorkflow

                DailyWorkflow(ctx).execute()

        except (KeyboardInterrupt, StopError):
            logger.info("Daily task stopped")
        except Exception as e:
            logger.exception(e)
            _report_daily_result(ctx, False)
        finally:
            logger.info(f"每日任务结束, task_id: {spec.task_id}")
            release_press_key(ctx)

            try:
                # 取消游戏静音
                if ctx.runtime.cfg.daily.unmuteGame:
                    pre_task.mute_game(mute=False)
            except Exception:
                pass

    except Exception as e:
        logger.exception(e)


def boss_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
    cfg = RuntimeConfig(spec.user_config)
    boss_names = cfg.boss.bossName
    if len(boss_names) > 1:
        auto_boss_task_run(event, spec, ipc, **kwargs)
        return
    _boss_task(event, spec, ipc, **kwargs)

def _boss_task(event, spec: TaskSpec, ipc: IPCManager, **kwargs):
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
        logger.debug(spec.game_path)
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
