#!/usr/bin/env python3
"""Seele 发布包打包工具。

把当前工作树（含未提交改动）打成 tar.gz，用于上传正式环境：
  - VERSION（根目录版本文件）
  - seele-backend/（排除 .venv / .env / uploads / 缓存等）
  - db-ops/（迁移脚本 + runner）
  - frontend-dist/（前端构建产物，来自 seele-frontend/dist）
  - deploy/seele-backend.service、deploy/remote-deploy.sh（参考）

用法:
    python scripts/package-release.py [--version X.Y.Z] [--out DIR]

默认版本取自 VERSION 文件，输出到 <仓库根>/release/。
"""

import argparse
import os
import tarfile
import time


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _exclude_backend(rel: str) -> bool:
    parts = rel.split("/")
    if any(p in parts for p in (".venv", "__pycache__", ".pytest_cache", "node_modules", "uploads", ".git")):
        return True
    name = parts[-1]
    return (
        name == ".env"
        or name.startswith(".env.bak")
        or name == ".env.local"
        or name.endswith(".pyc")
    )


def _exclude_dbops(rel: str) -> bool:
    name = rel.split("/")[-1]
    return name.startswith("seele_dump") or "__pycache__" in rel


def _add_tree(tf: tarfile.TarFile, src_root: str, arc_root: str, exclude) -> None:
    for root, dirs, files in os.walk(src_root):
        dirs[:] = [
            d
            for d in dirs
            if not exclude(os.path.join(os.path.relpath(root, src_root), d).replace("\\", "/"))
        ]
        for f in files:
            full = os.path.join(root, f)
            relp = os.path.relpath(full, src_root).replace("\\", "/")
            if exclude(relp):
                continue
            tf.add(full, arcname=f"{arc_root}/{relp}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Seele 发布包打包工具")
    parser.add_argument("--version", default=None, help="版本号，默认读取 VERSION 文件")
    parser.add_argument("--out", default=os.path.join(REPO_ROOT, "release"), help="输出目录，默认 <仓库根>/release")
    args = parser.parse_args()

    version_file = os.path.join(REPO_ROOT, "VERSION")
    version = args.version
    if not version:
        with open(version_file, encoding="utf-8") as f:
            version = f.read().strip()

    dist = os.path.join(REPO_ROOT, "seele-frontend", "dist")
    private_dist = os.path.join(REPO_ROOT, "seele-frontend", "private-dist")
    private_path_file = os.path.join(REPO_ROOT, "deploy", "private-path.txt")
    if not os.path.isdir(dist):
        parser.error(f"前端产物不存在: {dist}，请先执行 npm run build")
    if not os.path.isdir(private_dist):
        parser.error(f"私有前端产物不存在: {private_dist}，请先执行 npm run build")
    if not os.path.isfile(private_path_file):
        parser.error("私有网址配置不存在，请先执行 npm run build")
    with open(private_path_file, encoding="utf-8") as f:
        private_path = f.read().strip()
    import re
    if not re.fullmatch(r"/s/[a-f0-9]{32}/", private_path):
        parser.error("私有网址配置格式无效")

    os.makedirs(args.out, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    out = os.path.join(args.out, f"seele-release-{version}-{ts}.tar.gz")

    with tarfile.open(out, "w:gz") as tf:
        tf.add(version_file, arcname="VERSION")
        _add_tree(tf, os.path.join(REPO_ROOT, "seele-backend"), "seele-backend", _exclude_backend)
        _add_tree(tf, os.path.join(REPO_ROOT, "db-ops"), "db-ops", _exclude_dbops)
        _add_tree(tf, dist, "frontend-dist", lambda rel: False)
        _add_tree(tf, private_dist, f"frontend-dist{private_path.rstrip('/')}", lambda rel: False)
        tf.add(private_path_file, arcname="deploy/private-path.txt")
        tf.add(os.path.join(REPO_ROOT, "deploy", "seele-backend.service"), arcname="deploy/seele-backend.service")
        tf.add(os.path.join(REPO_ROOT, "deploy", "remote-deploy.sh"), arcname="deploy/remote-deploy.sh")

    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
