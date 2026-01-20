import os
import hashlib
import time
import logging
import aiofiles
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from celery.result import AsyncResult

# Import Worker & Schemas
from app.worker import process_pdf_task, celery_app
from app import schemas

# --- Logging Config ---
from app.logging_config import setup_logging
logger = setup_logging()

app = FastAPI(title="PDF Extractor")

# --- CORS ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Path Config ---
BASE_DIR = Path(__file__).parent.resolve()
TEMP_FOLDER = BASE_DIR / "temp_uploads"
OUTPUT_FOLDER = BASE_DIR / "outputs"
TEMP_FOLDER.mkdir(parents=True, exist_ok=True)
OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)

# 20MB Limit
MAX_FILE_SIZE = 20 * 1024 * 1024 

# --- Helper Functions ---

def calculate_file_hash(file_obj):
    """Calculate MD5 hash of a file object synchronously."""
    hash_md5 = hashlib.md5()
    file_obj.seek(0)
    for chunk in iter(lambda: file_obj.read(4096), b""):
        hash_md5.update(chunk)
    file_obj.seek(0)
    return hash_md5.hexdigest()

# --- Endpoints ---

@app.post("/api/v1/extract", response_model=schemas.ExtractResponse)
async def extract(file: UploadFile = File(...)):
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    
    if size > MAX_FILE_SIZE:
        raise HTTPException(400, f"File too large ({round(size/1024/1024,2)}MB). Limit 20MB.")
        
    # Check Magic Header
    header = file.file.read(4)
    file.file.seek(0)
    if header != b'%PDF':
        raise HTTPException(400, "Invalid file format. Helper check failed.")

    # Calculate Hash
    file_hash = calculate_file_hash(file.file)
    
    excel_filename = f"{file_hash}.xlsx" 
    expected_excel_path = OUTPUT_FOLDER / excel_filename
    
    # 2. Check Cache
    if expected_excel_path.exists():
        logger.info(f"Cache hit for {file_hash}")
        return schemas.ExtractResponse(
            status="cached",
            message="File already exists.",
            download_url=f"/api/v1/download/{excel_filename}?original_name={file.filename}",
            task_id=None
        )

    # 3. Check Server Config
    if not os.getenv("GEMINI_API_KEY"):
        logger.error("GEMINI_API_KEY not set on server")
        raise HTTPException(500, "Server Configuration Error (API Key Missing)")

    # 4. Save PDF Async
    pdf_save_path = TEMP_FOLDER / f"{file_hash}.pdf"
    
    try:
        async with aiofiles.open(pdf_save_path, 'wb') as out_file:
            # We must read from the start. calculate_file_hash reset the cursor to 0.
            while content := await file.read(1024 * 1024): # 1MB chunks
                await out_file.write(content)
    except Exception as e:
        logger.error(f"Failed to save file: {e}")
        raise HTTPException(500, "Failed to save uploaded file.")

    # 5. Dispatch Task (No API Key passed)
    task = process_pdf_task.delay(
        file_path=str(pdf_save_path), 
        original_filename=file.filename, 
        file_hash=file_hash              
    )
    
    logger.info(f"Task dispatched: {task.id} for {file_hash}")

    return schemas.ExtractResponse(
        status="processing",
        task_id=task.id,
        check_status_url=f"/api/v1/status/{task.id}"
    )

@app.get("/api/v1/status/{task_id}", response_model=schemas.TaskStatusResponse)
async def get_status(task_id: str):
    task_result = AsyncResult(task_id, app=celery_app)
    response = schemas.TaskStatusResponse(task_id=task_id, status=task_result.status)
    
    if task_result.status == 'SUCCESS':
        res = task_result.result
        if isinstance(res, dict) and res.get("status") == "success":
            hash_name = res.get("download_filename")
            # Note: The worker returns 'original_name' too.
            real_name = res.get("original_name")
            response.download_url = f"/api/v1/download/{hash_name}?original_name={real_name}"
            response.result = res
        else:
             response.result = res # Error info

    return response

@app.get("/api/v1/download/{filename}")
async def download_file(
    filename: str, 
    original_name: str = Query(None) 
):
    file_path = OUTPUT_FOLDER / filename
    
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    
    download_name = original_name if original_name else filename
    
    # Ensure extension
    if not download_name.endswith(".xlsx"):
        download_name = f"{Path(download_name).stem}.xlsx"

    return FileResponse(
        path=file_path,
        filename=download_name, 
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )

@app.delete("/api/v1/admin/cleanup", response_model=schemas.CleanupResponse)
async def cleanup_old_files(hours: int = 720):
    """Delete old temp/output files."""
    now = time.time()
    cutoff = now - (hours * 3600)
    deleted_count = 0
    
    folders_to_clean = [TEMP_FOLDER, OUTPUT_FOLDER]
    
    for folder in folders_to_clean:
        if not folder.exists(): continue
        for item in folder.iterdir():
            if item.is_file():
                if item.stat().st_mtime < cutoff:
                    try:
                        item.unlink()
                        deleted_count += 1
                        logger.info(f"Deleted old file: {item}")
                    except Exception as e:
                        logger.error(f"Error deleting {item}: {e}")
                        
    return schemas.CleanupResponse(
        status="success", 
        deleted_files=deleted_count, 
        message=f"Cleaned files older than {hours} hours"
    )