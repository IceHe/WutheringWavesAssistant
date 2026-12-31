import logging
import multiprocessing
import os
import queue
import subprocess
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Sequence, Dict

from src import __version__
from src.config.config import Config
from src.core.exceptions import StopError
from src.core.message import ProcessBridge, MessageBus, MsgSource
from src.core.runtime import RuntimeConfig, ResourceQuality
from src.core.tasks import EchoMergeProcessTask
from src.core.workflow import TaskSpec, IPCManager, GameLaunch
from src.util import hwnd_util, file_util, winreg_util
from src.service.daily_notifications import DailyReporter

logger = logging.getLogger(__name__)


class TaskOpsEnum(Enum):
    START = "START"
    SCHEDULED_START = "SCHEDULED_START"
    STOP = "STOP"


class TaskMonitor:

    def __init__(self, parent, running_tasks: Dict[str, Sequence], param_config_path: str, gui_win_id: int):
        self.parent = parent
        self.running_tasks: Dict[str, Sequence] = running_tasks
        self.param_config_path = param_config_path
        self.gui_win_id = gui_win_id

        # 参数快照
        self.rt_cfg = RuntimeConfig(Config.load_user_config())

        if ("DailyTask" in running_tasks and running_tasks["DailyTask"][2].scheduled
                and self.rt_cfg.daily.overseasAfterDaily):
            self.game_launch = self.get_game_launch(overseas=False)
            self.game_launch_overseas = self.get_game_launch(overseas=True)
            running_tasks["DailyTask"][2].overseas_launch = self.game_launch_overseas
        else:
            self.game_launch = self.get_game_launch()
        self.game_path = self.game_launch.executable
        self.daily_account = ""
        logger.info("Path: %s", self.game_path)

        # 游戏定时重启参数
        self.game_restart_duration = self._get_restart_duration()
        self.game_restart_time: float | None = None  # time.monotonic()

        # 任务重启冷却时间，防止异常时一直重启
        self.task_restart_cooldown = 20.0  # seconds
        self.task_restart_time: float | None = None  # time.monotonic()

        self._monitor_event = threading.Event()
        self._monitor_thread = threading.Thread(target=self.run)
        self._monitor_thread.daemon = True

    def start(self):
        self._monitor_event.set()
        self._monitor_thread.start()

    def stop(self, need_join: bool = True):
        self._monitor_event.clear()
        if need_join:
            self._monitor_thread.join()

    def run(self):
        # TODO 多任务运行管理
        if "EchoMergeProcessTask" in self.running_tasks:
            self._run_EchoMergeProcessTask(task_name="EchoMergeProcessTask")
            return
        if "DailyTask" in self.running_tasks:
            self._monitor_daily()
            return
        elif "SoarToTheBeatMacroReplayTask" in self.running_tasks:
            self._run_SoarToTheBeatTask("SoarToTheBeatMacroReplayTask")
            return
        elif "SoarToTheBeatMacroRecordTask" in self.running_tasks:
            self._run_SoarToTheBeatTask("SoarToTheBeatMacroRecordTask")
            return
        self._run_restart()

    def _monitor_daily(self):
        from src.gui.common.globals import globalSignal

        task_name = "DailyTask"
        process, event, _, ipc = self.running_tasks[task_name]
        reporter = DailyReporter(self.game_path)
        while self._monitor_event.is_set() and event.is_set() and not self.parent.ban_alarm.is_set():
            try:
                message = ipc.event_queue.get(timeout=1)
            except queue.Empty:
                if process.is_alive():
                    reporter.check_game()
                    continue
                # A normal exit flushes queued messages before the process dies.
                try:
                    message = ipc.event_queue.get_nowait()
                except queue.Empty:
                    reporter.finish("日常进程意外退出")
                    message = {"task": {task_name: "failed"}}
            if "daily_notice" in message:
                reporter.handle(*message["daily_notice"])
                if message["daily_notice"][0] == "overseas":
                    self.game_path = self.game_launch_overseas.executable
                self.parent.daily_run.value = str(reporter.run or "") if reporter.started else ""
                self.daily_account = reporter.account if reporter.started else ""
                continue
            status = message.get("task", {}).get(task_name)
            if self.parent.ban_alarm.is_set():
                return
            if status in ("finished", "failed"):
                reporter.finish("日常完成" if status == "finished" else "日常失败")
                # Give the worker time to release controls and restore game audio.
                for _ in range(20):
                    if not self._monitor_event.is_set() or not process.is_alive():
                        break
                    time.sleep(.1)
                if self._monitor_event.is_set():
                    self.parent.stop_task_in_monitor(task_name)
                    globalSignal.taskInfoBarSignal.emit(task_name, status, 3000)
                    exit_wwa = self.rt_cfg.daily.exitAfterDaily
                    close_game = self.rt_cfg.daily.closeGameAfterDaily and not getattr(self, "cloud", False)
                    if (status == "finished" and (exit_wwa or close_game)
                            and not self.parent.ban_alarm.is_set() and not self.parent.active_task_names()):
                        logger.info("全部日常完成，等待网站同步")
                        try:
                            self.parent.daily_sender.wait_for_sync(self.parent.daily_run.value, time.monotonic() + 15)
                        except Exception:
                            logger.exception("退出前网站同步失败")
                        if self.parent.ban_alarm.is_set() or self.parent.active_task_names():
                            return
                        if close_game and not self._close_game(wait=False):
                            logger.error("游戏关闭请求失败，取消自动退出 WWA")
                            globalSignal.taskInfoBarSignal.emit(task_name, "游戏关闭失败，请手动检查", 6000)
                            return
                        if close_game:
                            hwnd_util.close_game_launcher(self.game_path)
                        if not exit_wwa:
                            return
                        logger.info("日常结束，退出 WWA")
                        globalSignal.sysExitSignal.emit(0)
                return
        if not self.parent.ban_alarm.is_set():
            reporter.finish("日常已停止")

    def _run_SoarToTheBeatTask(self, task_name: str):
        logger.info("任务监控线程开始运行")
        try:
            sleep_seconds = 1
            from src.gui.common.globals import globalSignal
            while self._monitor_event.is_set():
                process_task, event, spec, ipc = self.running_tasks.get(task_name)
                if not event.is_set():
                    break
                try:
                    msg = ipc.event_queue.get_nowait()
                    logger.debug(f"event queue: {msg}")
                    task_msg = msg.get("task", {}).get(task_name)
                    if task_msg:
                        status = task_msg[0]
                        content = None
                        if len(task_msg) > 1:
                            content = task_msg[1]
                        if status in ["finished", "failed"]:
                            if task_name == "SoarToTheBeatMacroRecordTask":
                                self.parent.stop_task_in_monitor(task_name)
                                if status == "finished" and content:
                                    globalSignal.taskInfoBarSignal.emit("Macro Record: ",
                                                                        content if content else status, 6000)
                                else:
                                    globalSignal.taskInfoBarSignal.emit("Macro Record: ",
                                                                        content if content else status, 3000)
                            elif task_name == "SoarToTheBeatMacroReplayTask":
                                self.parent.stop_task_in_monitor(task_name)
                                globalSignal.taskInfoBarSignal.emit("Macro Replay: ", content if content else status,
                                                                    3000)
                            else:
                                self.parent.stop_task_in_monitor(task_name)
                            break
                except queue.Empty:
                    pass
                except Exception:
                    logger.exception("解析event queue消息异常")
                self._sleep(sleep_seconds)
        except KeyboardInterrupt:
            raise
        except StopError:
            pass
        except Exception:
            logger.exception("任务监控线程异常")
            raise
        finally:
            logger.debug("任务监控线程已停止")
        return

    def _run_EchoMergeProcessTask(self, task_name: str):
        logger.info("任务监控线程开始运行")
        # notice = {
        #     "DailyTask": "Daily Task",
        #     "EchoMergeProcessTask": "Data Merge",
        # }
        try:
            sleep_seconds = 3
            from src.gui.common.globals import globalSignal
            while self._monitor_event.is_set():
                process_task, event, spec, ipc = self.running_tasks.get(task_name)
                if not event.is_set():
                    break
                try:
                    msg = ipc.event_queue.get_nowait()
                    logger.debug(f"event queue: {msg}")
                    task_msg = msg.get("task", {}).get(task_name)
                    if task_msg in ["finished", "failed"]:
                        self.parent.stop_task_in_monitor(task_name)
                        globalSignal.taskInfoBarSignal.emit(task_name, task_msg, 3000)
                        break
                except queue.Empty:
                    pass
                except Exception:
                    logger.exception("解析event queue消息异常")
                self._sleep(sleep_seconds)
        except KeyboardInterrupt:
            raise
        except StopError:
            pass
        except Exception:
            logger.exception("任务监控线程异常")
            raise
        finally:
            logger.debug("任务监控线程已停止")
        return

    def _run_restart(self):
        """ 监控任务函数，用于重启异常退出的任务，对于刷boss任务，还会检查和重启游戏 """
        if not self.running_tasks:
            logger.warning("任务列表为空，任务监控线程退出")
            return

        logger.info("任务监控线程开始运行")
        try:
            first_sleep_seconds = 25
            # 检查游戏存活状态(重启游戏)
            if "AutoBossProcessTask" in self.running_tasks:
                is_alive = self._monitor_game()  # 重启游戏，等待直到完全启动
                if not is_alive:  # 游戏不存在任务会失败，立马启动监控拉起失败的任务
                    first_sleep_seconds = 0
            # 启动监控前等一会让任务进程先运行
            self._sleep(first_sleep_seconds)

            duration = 10  # seconds
            duration_before = 5  # seconds
            duration_after = duration - duration_before  # seconds

            while self._monitor_event.is_set():
                self._sleep(duration_before)

                # 定时重启(仅关闭游戏)
                if "AutoBossProcessTask" in self.running_tasks and self.game_restart_duration:
                    if not self.game_restart_time:
                        self.game_restart_time = time.monotonic()
                    elif time.monotonic() - self.game_restart_time > self.game_restart_duration:
                        self._close_game()
                        self.game_restart_time = time.monotonic()
                        self._sleep(5)

                if not self._monitor_event.is_set():
                    break

                # 检查游戏存活状态(重启游戏)
                if "AutoBossProcessTask" in self.running_tasks:
                    self._monitor_game()

                if not self._monitor_event.is_set():
                    break

                # 检查任务存活状态
                for k, v in self.running_tasks.copy().items():
                    if k == "MouseResetProcessTask":
                        continue
                    process_task, event, spec, ipc = v
                    if not event.is_set():
                        continue
                    self._sleep(1)
                    if self.parent.ban_alarm.is_set() or not event.is_set() or process_task.is_alive():
                        continue
                    if self.task_restart_time is None or time.monotonic() - self.task_restart_time > self.task_restart_cooldown:
                        self.task_restart_time = time.monotonic()
                        process_task.restart()

                self._sleep(duration_after)
        except KeyboardInterrupt:
            raise
        except StopError:
            pass
        except Exception:
            logger.exception("任务监控线程异常")
            raise
        finally:
            logger.info("任务监控线程已停止")

    def _monitor_game(self):
        """ 检查游戏状态，异常则触发重启动作 """
        is_alive = False
        try:
            if crash_hwnd := hwnd_util.get_ue4_client_crash_hwnd():
                is_alive = False
                logger.warning(f"The UE4-Client Game has crashed and will close")
                hwnd_util.force_close_process(crash_hwnd)
            elif hwnd_util.get_hwnd(self.game_path, force=True):
                is_alive = True
        except Exception:
            logger.exception("游戏不存在")
        if is_alive:
            return True
        logger.warning("开始重启游戏")
        # 等进程彻底结束
        self._sleep(8)
        self._restart_game()
        return False

    def _restart_game(self) -> bool:
        """ 监控到游戏异常时调用用于重启游戏 """
        start_time = time.monotonic()
        while time.monotonic() - start_time < 300:
            self._sleep(2)
            try:
                logger.info("先尝试关闭游戏")
                hwnd = hwnd_util.get_hwnd(self.game_path, force=True)
                if hwnd:
                    hwnd_util.force_close_process(hwnd)
                else:
                    logger.warning("游戏窗口不存在")
            except Exception:
                logger.error("游戏不存在")
            self._sleep(5)
            popen_args = [self.game_path]
            if self.game_launch.cmdline and len(self.game_launch.cmdline) > 1:
                popen_args.extend(self.game_launch.cmdline[1:])
            logger.debug(f"subprocess: {popen_args}")
            subprocess.Popen(
                popen_args,
                creationflags=subprocess.DETACHED_PROCESS
            )
            self._sleep(20)
            deadline = time.monotonic() + 4 * 60
            while time.monotonic() < deadline:
                try:
                    hwnd = hwnd_util.get_hwnd(self.game_path, force=True)
                    if hwnd:
                        logger.info("游戏已重启")
                        self._sleep(10)
                        return True
                except KeyboardInterrupt:
                    logger.warning("KeyboardInterrupt")
                    raise
                except StopError:
                    raise
                except Exception as e2:
                    logger.exception(e2)
                self._sleep(5)
        logger.error("游戏重启失败")
        return False

    def start_game(self):
        """ 监控任务开始时会调用一次用于启动游戏 """
        try:
            if hwnd_util.get_hwnd(self.game_path, force=True):
                return
            logger.warning("游戏不存在，开始启动游戏")
            popen_args = [self.game_path]
            if self.game_launch.cmdline and len(self.game_launch.cmdline) > 1:
                popen_args.extend(self.game_launch.cmdline[1:])
            logger.debug(f"subprocess: {popen_args}")
            subprocess.Popen(
                popen_args,
                creationflags=subprocess.DETACHED_PROCESS
            )
        except Exception as e:
            logger.exception(e)

    def _close_game(self, *, wait=True) -> bool:
        try:
            logger.info("正在关闭游戏，路径 %s", self.game_path)
            hwnd = hwnd_util.get_hwnd(self.game_path, force=True)
            if hwnd:
                hwnd_util.force_close_process(hwnd, wait=wait)
                logger.info("已确认游戏进程退出" if wait else "已发送游戏关闭请求")
                return True
            if hwnd_util.get_hwnds():
                logger.warning("存在游戏窗口，但路径不匹配")
                return False
            logger.info("游戏窗口已关闭")
            return True
        except Exception:
            logger.exception("关闭游戏时异常")
            return False

    def _get_restart_duration(self) -> int | None:
        """ 获取定时重启时间 秒，为空则是关闭定时 """
        try:
            # 定时重启开启时间，格式: 时#分#秒 或 Close
            restart_duration = self.rt_cfg.boss.restartInterval
            if restart_duration < 10:
                logger.warning("定时重启周期过短: %ss, 自动关闭定时", restart_duration)
                return None
            logger.info("已开启定时重启游戏，周期: %ss", restart_duration)
            return restart_duration
        except Exception:
            return None

    # def get_game_path(self) -> str | None:
    #     hwnds = hwnd_util.get_hwnds()
    #     if not hwnds:  # 没有运行中的游戏，则按配置来
    #         return self.param_config.get_game_path()
    #     if len(hwnds) == 1:
    #         hwnd = hwnds[0]  # 运行中的最优先，不管配置
    #     else:  # 多个游戏同时运行，优先选自定义配置的
    #         hwnd = None
    #         if self.param_config.gamePath and self.param_config.gamePath != "Auto":
    #             hwnd = hwnd_util.filter_hwnds(hwnds, self.param_config.gamePath)
    #         if not hwnd:
    #             hwnd = hwnds[0]
    #     return hwnd_util.get_exe_path_from_hwnd(hwnd)

    def get_game_launch(self, *, overseas=None):
        # A running window from the other installation must never replace a pinned client.
        hwnds = hwnd_util.get_hwnds() if overseas is None else []
        if not hwnds:  # 没有运行中的游戏，则按配置来
            executable = (self.rt_cfg.game.gamePath if overseas is None
                          else winreg_util.get_install_path(overseas=overseas))
            if executable is None:
                return GameLaunch(None, [])
            game_path = str(executable)

            def _get_qualities():
                content = Path(game_path).parent / "Client/Content"
                if not content.is_dir():
                    return None
                # 极致放最后
                resource_qualities = [ResourceQuality.HD.value, ResourceQuality.SD.value, ResourceQuality.UHD.value]
                res = []
                for q in resource_qualities:
                    if content.joinpath(q).is_dir():
                        res.append(q)
                return res

            # 到游戏目录里找资源包，若没有找到配置文件里设置的资源包，重置为当前有的资源包
            qualities = _get_qualities()
            quality = self.rt_cfg.game.resourceQuality.value
            if qualities and quality.upper() not in qualities:
                logger.warning(f"Invalid resource quality: {quality}, reset to: {qualities[0]}")
                quality = qualities[0]

            # 极致uhd，高清hd，流畅sd
            # -SkipSplash -krqlv=hd -dx11
            return GameLaunch(game_path, [game_path, f"-krqlv={quality.lower()}", "-SkipSplash"])
        if len(hwnds) == 1:
            hwnd = hwnds[0]  # 运行中的最优先，不管配置
        else:  # 多个游戏同时运行，优先选自定义配置的
            hwnd = None
            if self.rt_cfg.game.gamePath:
                hwnd = hwnd_util.filter_hwnds(hwnds, str(self.rt_cfg.game.gamePath))
            if not hwnd:
                hwnd = hwnds[0]

        exe_path, cmdline = hwnd_util.get_process_info_from_hwnd(hwnd)
        game_path = hwnd_util.get_ww_exe_path(exe_path) or exe_path
        if game_path is None:
            return GameLaunch(None, [])

        final_cmdline = None
        if cmdline:
            try:
                for cmd_arg in cmdline:
                    if cmd_arg and cmd_arg.startswith("-krqlv="):
                        final_cmdline = [game_path, cmd_arg]
                        break
            except Exception as e:
                logger.exception(e)
        if not final_cmdline:
            final_cmdline = [game_path, f"-krqlv={self.rt_cfg.game.resourceQuality.value.lower()}"]
        return GameLaunch(game_path, final_cmdline)

    def _sleep(self, sleep_seconds: float) -> None:
        if sleep_seconds <= 0:
            return
        while sleep_seconds > 0:
            if not self._monitor_event.is_set():
                raise StopError()
            if sleep_seconds <= 1.0:
                time.sleep(sleep_seconds)
            else:
                time.sleep(1)
            sleep_seconds -= 1


class MainController:

    def __init__(self):
        from src.service import daily_sync
        self.daily_sender = daily_sync.start()
        logger.debug("Initializing %s", self.__class__.__name__)

        from src.core.tasks import (
            AutoBossProcessTask,
            SoarToTheBeatMacroReplayTask,
            SoarToTheBeatMacroRecordTask,
            DailyTask,
            ExploreTask,
        )

        self.tasks = {
            "AutoBossProcessTask": AutoBossProcessTask,
            "EchoMergeProcessTask": EchoMergeProcessTask,
            "SoarToTheBeatMacroReplayTask": SoarToTheBeatMacroReplayTask,
            "SoarToTheBeatMacroRecordTask": SoarToTheBeatMacroRecordTask,
            "DailyTask": DailyTask,
            "ExploreTask": ExploreTask,
        }
        self.running_tasks: Dict[str, Sequence] = {}
        import ctypes
        self.daily_run = multiprocessing.Array(ctypes.c_wchar, 256)
        self.ban_alarm = multiprocessing.Event()
        self.ban_shutdown = threading.Thread(target=self._wait_for_ban, name="ban-shutdown", daemon=True)
        self._lock = threading.Lock()

        self.task_monitor = None

        self.param_config_path = file_util.get_temp_config("param-config.json")
        self.gui_win_id = None

        self.msg_bus = MessageBus()
        # 跨进程桥
        self.proc_bridge = ProcessBridge(self.msg_bus)
        self.proc_bridge.start()
        self.ban_shutdown.start()
        # 注册订阅
        # self.msg_bus.subscribe(lambda _msg: logger.warning(_msg), source=MsgSource.DAILY_TASK)

    def _wait_for_ban(self):
        self.ban_alarm.wait()
        logger.critical("检测到游戏封禁提示，停止所有任务并退出 WWA")
        if self.task_monitor:
            self.task_monitor.stop(False)
        tasks = list(self.running_tasks.values())
        for _, event, _, _ in tasks:
            event.clear()
        try:
            from src.service.daily_notifications import publish
            account = self.task_monitor.daily_account if self.task_monitor else ""
            text = f"鸣潮 · 封禁警报 · {account or '当前账号'}\n游戏出现账号封禁提示，WWA 已停止全部任务并退出账号轮换，请人工核查。"

            def alert():
                if not publish(text, urgent=True):
                    logger.error("封禁告警发送失败")

            # Don't let a slow connection hold up termination or bypass the exit path.
            sender = threading.Thread(target=alert, name="ban-ntfy", daemon=True)
            sender.start()
            for task, _, _, _ in tasks:
                try:
                    task.stop(.1)
                except Exception:
                    logger.exception("Emergency task stop failed")
            deadline = time.monotonic() + 15
            self.daily_sender.wait_for_sync(self.daily_run.value, deadline)
            sender.join(timeout=max(0, min(8, deadline - time.monotonic())))
            if sender.is_alive():
                logger.error("封禁告警发送超时")
        finally:
            if self.task_monitor:
                self.task_monitor._close_game(wait=False)
            if "--task" not in sys.argv and not any(arg.startswith("--task=") for arg in sys.argv):
                from src.gui.common.globals import globalSignal
                globalSignal.sysExitSignal.emit(1)

    def active_task_names(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self.running_tasks)

    def execute(self, task_name: str, task_ops: str):
        logger.debug("task_name: %s, task_ops: %s", task_name, task_ops)
        with self._lock:
            if task_ops in (TaskOpsEnum.START.value, TaskOpsEnum.SCHEDULED_START.value):
                if self.ban_alarm.is_set():
                    return False, "检测到账号封禁，所有任务已停止"
                logger.info("准备开启任务: %s", task_name)
                if self.running_tasks.get(task_name):
                    logger.warning("任务已存在，请勿重复提交")
                    return False, "任务已存在，请勿重复提交"

                self._run_task(task_name, scheduled=task_ops == TaskOpsEnum.SCHEDULED_START.value)

                logger.info(f"v{__version__}, 任务已提交: {task_name}")
                return True, "任务已提交"
            elif task_ops == TaskOpsEnum.STOP.value:
                logger.info("准备关闭任务: %s", task_name)
                if not self.running_tasks.get(task_name):
                    logger.warning("任务不存在，无需关闭")
                    return True, "任务不存在，无需关闭"

                self._stop_task(task_name)

                logger.info(f"v{__version__}, 任务已停止: {task_name}")
                return True, "任务已停止"
            else:
                raise NotImplementedError(f"不支持的类型{task_ops}")

    def _run_task(self, task_name: str, *, scheduled=False):
        spec = TaskSpec(scheduled=scheduled)
        ipc = IPCManager()
        ipc.daily_run = self.daily_run
        ipc.ban_alarm = self.ban_alarm

        if task_name in []:
            ipc.log_queue = None
            ipc.event_queue = queue.Queue(maxsize=200)

            event = threading.Event()
        else:
            from src.config import logging_config
            ipc.log_queue = logging_config.get_log_queue()
            ipc.event_queue = multiprocessing.Queue(maxsize=200)

            event = multiprocessing.Event()
        event.set()
        ipc.proc_queue = self.proc_bridge.queue

        task_builder = self.tasks.get(task_name)
        kwargs = {}
        task = task_builder.build(args=(event, spec, ipc), kwargs=kwargs, daemon=True)
        running_task = (task, event, spec, ipc)
        monitor = TaskMonitor(self, {**self.running_tasks, task_name: running_task}, self.param_config_path, self.gui_win_id)

        # logger.info(f"task_id: {spec.task_id}")
        spec.task_name = task_name
        spec.leader_pid = os.getpid()
        spec.gui_win_id = self.gui_win_id
        spec.cli_args = sys.argv
        spec.game_launch = monitor.game_launch
        spec.user_config = Config.snapshot()
        if task_name in ["AutoBossProcessTask", "EchoMergeProcessTask", "DailyTask"]:
            spec.ocr_use_gpu = True
        else:
            spec.ocr_use_gpu = False

        if self.ban_alarm.is_set():
            return
        task.start()
        self.running_tasks[task_name] = running_task
        self.task_monitor = monitor
        if self.ban_alarm.is_set():
            event.clear()
            task.stop(.1)
            return
        monitor.start()

    def _stop_task(self, task_name: str):
        """前端发起任务结束，清理任务数据，关闭监控线程"""
        logger.debug(f"stop_task: %s", task_name)
        self.task_monitor.stop()
        self.task_monitor = None

        task, event, spec, ipc = self.running_tasks[task_name]
        event.clear()
        task.stop(0.1)
        self.running_tasks.pop(task_name)

    def stop_task_in_monitor(self, task_name: str):
        """任务结束，监控线程调用，清理任务数据，回调前台"""
        with self._lock:
            if task_name in self.running_tasks:
                logger.info("stop_task_in_monitor: %s", task_name)
                task, event, spec, ipc = self.running_tasks[task_name]
                event.clear()
                task.stop(0.1)
                self.running_tasks.pop(task_name)

                from src.gui.common.globals import globalSignal
                globalSignal.taskFinishedSignal.emit(task_name)

    def stop(self):
        logger.info("关闭主窗口")
        if self.task_monitor:
            self.task_monitor.stop(False)
        for task_name, value in self.running_tasks.items():
            if not value:
                continue
            task, event, spec, ipc = value
            event.clear()
            task.stop(0)

    def set_gui_win_id(self, gui_win_id: int):
        logger.debug("gui_win_id: %s", gui_win_id)
        self.gui_win_id = gui_win_id

# if __name__ == '__main__':
#     from src.config import logging_config
#
#     logging_config.setup_logging_test()
#     main_controller = MainController()
#
#     # main_controller.execute("MouseResetController", TaskOpsEnum.START.value)
#     main_controller.execute("AutoBossController", TaskOpsEnum.START.value)
#     # main_controller.execute("AutoPickupController", TaskOpsEnum.START.value)
#     # main_controller.execute("AutoStoryController", TaskOpsEnum.START.value)
#     # main_controller.execute("DailyActivityController", TaskOpsEnum.START.value)
#     time.sleep(10000000)
