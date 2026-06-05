import os
import re
import subprocess
import uuid
import shutil
from fastapi import FastAPI, UploadFile, HTTPException, BackgroundTasks, Request, Form
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

app = FastAPI(title="Nested Container PDF Compressor")

TIMEOUT_SECONDS = 60
JOBS_DIR = "/tmp/jobs"

os.makedirs(JOBS_DIR, exist_ok=True)


def parse_size(size_str: str, default: int) -> int:
    """
    Parses dynamic size declarations (e.g. 50M, 100MB, 52428800) into bytes.
    """
    s = size_str.strip().upper()
    if s.isdigit():
        return int(s)

    match = re.match(r"^(\d+(?:\.\d+)?)\s*([KMG]B?)$", s)
    if match:
        number, unit = match.groups()
        multiplier = {
            "K": 1024, "KB": 1024,
            "M": 1024**2, "MB": 1024**2,
            "G": 1024**3, "GB": 1024**3
        }[unit]
        return int(float(number) * multiplier)
    return default


# Configure limits dynamically from environment
MAX_FILE_SIZE_ENV = os.getenv("MAX_FILE_SIZE", "50M")
MAX_PAYLOAD_SIZE = parse_size(MAX_FILE_SIZE_ENV, 50 * 1024 * 1024)

WORKER_MAX_MEMORY_ENV = os.getenv("WORKER_MAX_MEMORY", "256m").strip().lower()
# Strict validation of memory format to ensure OCI/Podman compatibility
if not re.match(r"^\d+[kmg]$", WORKER_MAX_MEMORY_ENV):
    print(f"Warning: Invalid WORKER_MAX_MEMORY '{WORKER_MAX_MEMORY_ENV}'. Falling back to '256m'.")
    WORKER_MAX_MEMORY = "256m"
else:
    WORKER_MAX_MEMORY = WORKER_MAX_MEMORY_ENV


class LimitBodySizeMiddleware(BaseHTTPMiddleware):
    """Enforces request maximum length limits directly at the webserver layer."""
    async def dispatch(self, request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH"):
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > MAX_PAYLOAD_SIZE:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": f"Payload too large. Maximum size allowed is {MAX_FILE_SIZE_ENV}."}
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."}
                    )
        return await call_next(request)


# Register the size restriction middleware
app.add_middleware(LimitBodySizeMiddleware)


def validate_and_parse_quality(quality_str: str) -> dict:
    """
    Performs strict validation on the quality parameter.
    Allows recognized presets or integer DPI values between 50 and 300.
    """
    q = quality_str.strip().lower()

    presets = {
        "screen": "/screen",
        "/screen": "/screen", # 72 DPI
        "ebook": "/ebook",
        "/ebook": "/ebook", # 150 DPI
        "printer": "/printer",
        "/printer": "/printer", # 300 DPI
        "prepress": "/prepress",
        "/prepress": "/prepress", # 300 DPI (high-fidelity)
        "default": "/default",
        "/default": "/default" # original DPI
    }

    if q in presets:
        return {"type": "preset", "value": presets[q]}

    if q.isdigit():
        dpi = int(q)
        if 50 <= dpi <= 300:
            return {"type": "dpi", "value": dpi}

    raise HTTPException(
        status_code=400,
        detail=(
            "Invalid 'quality' parameter. Must be a recognized preset "
            "('screen', 'ebook', 'printer', 'prepress', 'default') "
            "or an integer DPI value between 50 and 300."
        )
    )


def validate_pdf(file_path: str) -> bool:
    try:
        with open(file_path, 'rb') as f:
            return f.read(4) == b'%PDF'
    except Exception:
        return False


def clean_job_directory(path: str):
    try:
        if os.path.exists(path):
            shutil.rmtree(path)
    except Exception as e:
        print(f"Error cleaning ephemeral directory {path}: {e}")


@app.get("/", response_class=PlainTextResponse)
async def read_root():
    """Simple root endpoint returning 'ok'."""
    return "OK"


@app.get("/health")
async def health_check():
    """Simple status endpoint for tracking orchestrator readiness."""
    return {"status": "healthy"}


@app.get("/version")
async def version_check():
    """Returns the API service version."""
    return {"version": "1.0.0"}


@app.post("/compress")
async def compress_pdf(
    background_tasks: BackgroundTasks,
    file: UploadFile,
    quality: str = Form("ebook")
):
    if not file.filename.lower().endswith('.pdf'):
        raise HTTPException(status_code=400, detail="Only PDF format is accepted.")

    quality_info = validate_and_parse_quality(quality)

    job_id = str(uuid.uuid4())
    job_dir = os.path.join(JOBS_DIR, job_id)
    input_path = os.path.join(job_dir, "input.pdf")
    output_path = os.path.join(job_dir, "output.pdf")

    try:
        os.makedirs(job_dir, exist_ok=True)

        # 1. Stream input file to RAM-backed local /tmp with runtime threshold checking
        total_bytes = 0
        with open(input_path, "wb") as f:
            while chunk := await file.read(8192):
                total_bytes += len(chunk)
                if total_bytes > MAX_PAYLOAD_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File size exceeds the {MAX_FILE_SIZE_ENV} limit."
                    )
                f.write(chunk)

        if not validate_pdf(input_path):
            raise HTTPException(status_code=400, detail="Invalid PDF structural header.")

        # Assign read/write permissions to allow nested worker access
        os.chmod(job_dir, 0o777)
        os.chmod(input_path, 0o666)

        # Build custom quality arguments
        if quality_info["type"] == "preset":
            quality_args = [f"-dPDFSETTINGS={quality_info['value']}"]
        else:
            dpi = quality_info["value"]
            quality_args = [
                "-dDownsampleColorImages=true",
                f"-dColorImageResolution={dpi}",
                "-dDownsampleGrayImages=true",
                f"-dGrayImageResolution={dpi}",
                "-dDownsampleMonoImages=true",
                f"-dMonoImageResolution={dpi}",
                "-dColorImageDownsampleThreshold=1.0",
                "-dGrayImageDownsampleThreshold=1.0",
                "-dMonoImageDownsampleThreshold=1.0",
            ]

        # 2. Run nested rootless container locally with dynamically verified memory parameters
        podman_cmd = [
            "podman", "run", "--rm",
            "--network", "none",
            "--ipc", "host",
            "--memory", WORKER_MAX_MEMORY,          # Configurable memory
            "--memory-swap", WORKER_MAX_MEMORY,     # Disabled swap using identical memory bounds
            "--cpus", "1.0",
            "--pids-limit", "16",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--tmpfs", "/tmp:rw,size=16m,mode=1777",
            # Bypasses the OCI runtime dev/mqueue mount blocker
            "--mount", "type=bind,source=/dev/null,target=/dev/mqueue",
            "-v", f"{job_dir}:/workspace:Z",
            "ghostscript-hardened:latest",
            "-sDEVICE=pdfwrite",
            "-dCompatibilityLevel=1.4",
        ] + quality_args + [
            "-dNOPAUSE",
            "-dQUIET",
            "-dBATCH",
            "-dSAFER",
            "-sOutputFile=/workspace/output.pdf",
            "/workspace/input.pdf"
        ]

        result = subprocess.run(
            podman_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS
        )

        if result.returncode != 0:
            stderr_msg = result.stderr.decode('utf-8', errors='ignore')
            raise HTTPException(
                status_code=500,
                detail=f"Nested container failed execution. Error: {stderr_msg.strip()}"
            )

        if not os.path.exists(output_path):
            raise HTTPException(status_code=500, detail="No output generated.")

        background_tasks.add_task(clean_job_directory, job_dir)

        return FileResponse(
            output_path,
            media_type="application/pdf",
            filename=f"compressed_{file.filename}"
        )

    except subprocess.TimeoutExpired:
        background_tasks.add_task(clean_job_directory, job_dir)
        raise HTTPException(status_code=504, detail="Processing timed out.")
    except Exception as e:
        clean_job_directory(job_dir)
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=500, detail="Internal processing error.")
