#!/usr/bin/env python3
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


def _start_db_tunnel(target: str, remote_host: str, remote_port: int, timeout: int = 10,
                     local_port: int | None = None):
    """把本机回环端口转发到服务器数据库；只在配置了 SSH 目标时使用。"""
    if local_port is None:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            local_port = probe.getsockname()[1]
    command = [
        'ssh', '-N', '-o', 'BatchMode=yes',
        '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ServerAliveInterval=30',
        '-o', 'ServerAliveCountMax=3',
        '-o', 'TCPKeepAlive=yes',
        '-o', f'ConnectTimeout={timeout}',
        '-L', f'127.0.0.1:{local_port}:{remote_host}:{remote_port}',
        target,
    ]
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = process.stderr.read().decode('utf-8', errors='replace').strip()
            process.stderr.close()
            raise RuntimeError(f'SSH 数据库隧道启动失败: {detail or "进程已退出"}')
        try:
            with socket.create_connection(('127.0.0.1', local_port), timeout=0.25):
                return process, local_port
        except OSError:
            time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    process.stderr.close()
    raise RuntimeError('SSH 数据库隧道启动超时')


def _watch_db_tunnel(holder: dict, target: str, remote_host: str, remote_port: int,
                     local_port: int):
    """隧道意外断开时在原端口重建，避免后端长期 500。"""
    while not holder.get('stopping'):
        time.sleep(10)
        process = holder.get('process')
        if process is not None and process.poll() is None:
            continue
        if process is not None:
            try:
                process.stderr.close()
            except Exception:
                pass

        for attempt in range(1, 7):
            if holder.get('stopping'):
                return
            try:
                process, _ = _start_db_tunnel(
                    target, remote_host, remote_port, local_port=local_port,
                )
                holder['process'] = process
                print(f'[start.py] SSH 数据库隧道已重建 (127.0.0.1:{local_port})')
                break
            except Exception as exc:
                print(f'[start.py] SSH 数据库隧道重建失败 ({attempt}/6): {exc}')
                time.sleep(5)


def _verify_health(port: int, timeout: int = 10):
    """启动后验证端口真正可访问，避免 Windows 僵尸连接问题。"""
    deadline = time.time() + timeout
    url = f'http://127.0.0.1:{port}/health'
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    print(f'[start.py] 后端启动验证通过 ({url})')
                    return
        except (urllib.error.URLError, TimeoutError, ConnectionRefusedError):
            pass
        time.sleep(0.5)
    print(f'[start.py] 警告: {timeout}s 内无法访问 {url}，后端可能未正常启动')


if __name__ == '__main__':
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, BASE_DIR)

    from app.config import get_settings
    settings = get_settings()

    tunnel = None
    tunnel_holder = {}
    if settings.db_ssh_target:
        tunnel, local_port = _start_db_tunnel(
            settings.db_ssh_target, settings.db_ssh_db_host, settings.db_port,
        )
        tunnel_holder['process'] = tunnel
        os.environ['DB_HOST'] = '127.0.0.1'
        os.environ['DB_PORT'] = str(local_port)
        print(f'[start.py] SSH 数据库隧道已就绪 (127.0.0.1:{local_port})')
        threading.Thread(
            target=_watch_db_tunnel,
            args=(tunnel_holder, settings.db_ssh_target, settings.db_ssh_db_host,
                  settings.db_port, local_port),
            daemon=True,
        ).start()

    # 后台线程验证端口可用性
    threading.Thread(
        target=_verify_health,
        args=(settings.app_port,),
        daemon=True,
    ).start()

    import uvicorn
    try:
        uvicorn.run(
            'app.main:app',
            reload=settings.uvicorn_reload,
            port=settings.app_port,
            app_dir=BASE_DIR,
            reload_dirs=[BASE_DIR] if settings.uvicorn_reload else None
        )
    finally:
        tunnel_holder['stopping'] = True
        process = tunnel_holder.get('process') or tunnel
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process.stderr.close()

