"""准备超四小时实例的隔离镜像。下载和构建均显式开启，构建阶段禁止联网。"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

import httpx

from mewcode.evaluation.horizon.scoring import InfrastructureError, resolve_image

from .cases import verify
from .prepare import acquire, download, wheel

_LOCK_SHA = "955e6f4103ebe153754a67cd66ba4230157e94de240bdc40bd6b293ad990e304"
_IMAGES = {
    "official": "docker.io/library/python",
    "daocloud": "docker.m.daocloud.io/library/python",
}
_MIRRORS = {
    "official": "https://conda.anaconda.org/conda-forge/",
    "ustc": "https://mirrors.ustc.edu.cn/anaconda/cloud/conda-forge/",
}


def plan(python: str, registry: str):
    if registry not in _IMAGES or python not in {"3.9", "3.10"}:
        raise ValueError("不支持的基础镜像或版本")
    data = Path(__file__).with_name("long-dependencies.json").read_bytes()
    lock = json.loads(verify(data.replace(b"\r\n", b"\n"), _LOCK_SHA))
    image = _IMAGES[registry] + "@" + lock["python" + python.replace(".", "")]
    if python == "3.9":
        file = f"""FROM {image}
COPY deps/ /w/
RUN python -m pip install --no-index --no-deps --disable-pip-version-check --no-cache-dir --no-compile /w/*.whl && python -m pip check
"""
        return image, lock["wheels"], {"Dockerfile": file.encode()}

    files = lock["conda"]
    tool = lock["archive"]
    # 显式文件只指向已验证的本地包，下载器不进入最终测试镜像。
    explicit = "@EXPLICIT\n" + "".join(
        "file:///pkgs/" + k + "\n" for k in files if k != tool
    )
    file = f"""FROM {image} AS setup
COPY pkgs /pkgs
COPY explicit.txt /explicit.txt
RUN python -c "import os,tarfile; f=tarfile.open('/pkgs/{tool}'); open('/mm','wb').write(f.extractfile('bin/micromamba').read()); os.chmod('/mm',0o755)" && /mm create -y --no-rc --offline -r /cache -p /opt/runner -f /explicit.txt
FROM {image}
COPY --from=setup /opt/runner /opt/runner
ENV PATH=/opt/runner/bin:$PATH \\
    CONDA_PREFIX=/opt/runner \\
    ESMFMKFILE=/opt/runner/lib/esmf.mk \\
    NUMBA_CACHE_DIR=/tmp/numba \\
    MPLCONFIGDIR=/tmp/matplotlib
RUN python -I -c "import sys; assert sys.version_info[:2] == (3, 10); import pytest,numpy,pandas,dask,scipy"
"""
    return (
        image,
        files,
        {"Dockerfile": file.encode(), "explicit.txt": explicit.encode()},
    )


def pack(stream, root: Path, files: dict, instructions: dict, prefix: str):
    """只将摘要锁定的材料放入构建上下文，避免带入配置或用户目录。"""
    with tarfile.open(fileobj=stream, mode="w") as archive:

        def add(name, body):
            entry = tarfile.TarInfo(name)
            entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))

        for name, content in instructions.items():
            add(name, content)
        for name, sha in files.items():
            add(f"{prefix}/{name}", verify((root / name).read_bytes(), sha))


def setup(
    root: Path, python: str, registry: str, mirror: str, *, fetch=False, build=False
):
    image, files, instructions = plan(python, registry)
    if fetch:
        with httpx.Client(timeout=90, trust_env=False, follow_redirects=True) as client:
            for name, sha in files.items():

                def get(filename=name):
                    if python == "3.9":
                        return wheel(client, filename)
                    return download(client, _MIRRORS[mirror] + filename)

                acquire(root / name, sha, get)
    if not build:
        for name, sha in files.items():
            verify((root / name).read_bytes(), sha)
        print(f"已校验 {len(files)} 个固定依赖，基础镜像 {image}")
        return

    resolve_image(image)
    with tempfile.TemporaryFile() as stream:
        pack(stream, root, files, instructions, "deps" if python == "3.9" else "pkgs")
        stream.seek(0)
        result = subprocess.run(
            ["docker", "build", "--quiet", "--network=none", "--pull=false", "-"],
            stdin=stream,
            stdout=subprocess.PIPE,
            timeout=900,
            check=True,
        )
    candidate = result.stdout.decode().strip()
    if not re.fullmatch("sha256:[a-f0-9]{64}", candidate):
        raise ValueError("无法识别构建产物")
    print(resolve_image(candidate))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--python", choices=["3.9", "3.10"], required=True)
    parser.add_argument("--registry", choices=list(_IMAGES), default="official")
    parser.add_argument("--mirror", choices=list(_MIRRORS), default="official")
    parser.add_argument("--fetch", action="store_true", help="允许下载公开依赖")
    parser.add_argument(
        "--build", action="store_true", help="离线构建并打印本机镜像 ID"
    )
    args = parser.parse_args()
    try:
        setup(
            args.directory,
            args.python,
            args.registry,
            args.mirror,
            fetch=args.fetch,
            build=args.build,
        )
    except (
        httpx.HTTPError,
        InfrastructureError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(
            2,
            f"准备长任务环境失败，检查基础镜像、锁定包及容器服务（{type(exc).__name__}）\n",
        )


if __name__ == "__main__":
    main()
