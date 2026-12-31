"""在独立进程里跑吃 CPU 的解析（网页正文、PDF），超时强杀。"""

import logging
import multiprocessing
import os
from collections.abc import Callable


def _worker(fn: Callable, arg, conn) -> None:
    # fork 复制了父进程的锁状态：立刻禁用 logging，避免在可能已死锁的日志锁上挂起
    logging.disable(logging.CRITICAL)
    try:
        conn.send(fn(arg))
    except Exception:
        pass  # 不发结果直接关管道，父进程按失败处理
    finally:
        conn.close()


def run_killable(fn: Callable, arg, timeout: float):
    """在独立进程里跑 fn(arg)，返回它的结果；超时（强杀）或出错返回 None。fn 要是模块顶层函数。

    解析是 CPU 密集的纯 Python 工作，放线程里会长时间占住 GIL、饿死事件循环
    （LLM 流没人消费、Telegram 轮询停摆）；独立进程不共享 GIL 且可强杀。
    先 poll+recv 再收尸，避免「子进程写管道阻塞 vs 父进程 join 等退出」互等。
    本函数本身阻塞，调用方需套 asyncio.to_thread——看管进程的线程只在 poll/join 上休眠，不占 GIL。
    fn 用到的第三方库要在父进程启动时就导入好：运行期 fork 时若其他线程恰好持有 import 锁，
    子进程内再 import 会永久死锁。
    """
    ctx = multiprocessing.get_context("fork" if os.name == "posix" else "spawn")
    recv_conn, send_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_worker, args=(fn, arg, send_conn), daemon=True)
    proc.start()
    send_conn.close()  # 关闭父进程持有的写端，EOF 语义才正确
    try:
        result = recv_conn.recv() if recv_conn.poll(timeout) else None
    except (EOFError, OSError):
        result = None
    finally:
        recv_conn.close()
    if proc.is_alive():
        proc.terminate()
        proc.join(1)
        if proc.is_alive():
            proc.kill()
    proc.join(1)
    return result
