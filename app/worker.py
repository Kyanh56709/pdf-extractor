import os
import json
import logging
import pandas as pd
from pathlib import Path
from celery import Celery
from sqlalchemy import create_engine, text 
from app.core_logic import extract_data_from_pdf

# --- Logging Config ---
from app.logging_config import setup_logging
logger = setup_logging()

# --- Config ---
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
celery_app = Celery('pdf_worker', broker=REDIS_URL, backend=REDIS_URL)

# Fix Paths: Relative to this file
BASE_DIR = Path(__file__).parent.resolve()
OUTPUT_FOLDER = BASE_DIR / "outputs"
OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)

DB_URL = os.getenv("DB_URL", "postgresql://postgres:abcd1234@db:5432/postgres")
engine = create_engine(DB_URL, pool_pre_ping=True)

@celery_app.task(name="process_pdf_task", bind=True, max_retries=3, default_retry_delay=10)
def process_pdf_task(self, file_path, original_filename, file_hash):
    """
    file_path: Đường dẫn file PDF tạm (tên là hash.pdf)
    original_filename: Tên thật của file (ví dụ: Bao_cao_2024.pdf)
    file_hash: Mã MD5 của file (ví dụ: a1b2c3d4...)
    """
    try:
        logger.info(f"Worker processing Hash: {file_hash} (Real Name: {original_filename})")
        
        # Load API Key securely from Env
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            logger.error("Missing GEMINI_API_KEY in worker environment")
            return {"status": "error", "message": "Worker missing API Configuration"}

        # 1. Bóc tách dữ liệu
        raw_data = extract_data_from_pdf(file_path, api_key)
        
        if not raw_data:
            logger.warning(f"No data extracted for {file_hash}")
            return {"status": "warning", "message": "No data found"}

        df = pd.DataFrame(raw_data)

        # 2. Gắn Metadata (Hash + Tên gốc)
        df['source_file'] = original_filename
        df['file_hash'] = file_hash  

        # 3. Xử lý dữ liệu (Convert JSON, Clean Number)
        if 'extra_data' in df.columns:
            df['extra_data'] = df['extra_data'].apply(
                lambda x: json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else None
            )
        
        # Clean numeric columns
        for col in ['so_tien', 'so_lao_dong', 'so_thang_no']:
            if col in df.columns:
                s = df[col].astype(str)
                if col == 'so_thang_no':
                    s = s.str.replace(',', '.')
                else:
                    s = s.str.replace(r'[^\d]', '', regex=True)
                
                df[col] = pd.to_numeric(s, errors='coerce')
        
        if 'so_lao_dong' in df.columns:
             df['so_lao_dong'] = df['so_lao_dong'].astype('Int64')

        # 4. Save to DB
        try:
            # Ensure columns match DB Schema
            db_cols = [
                'ma_so', 'ten_khach_hang', 'dia_chi', 'so_tien', 
                'so_lao_dong', 'so_thang_no',
                'province_name', 'report_period', 'file_hash', 
                'source_file', 'group_context', 'currency_unit', 'extra_data'
            ]
            
            # Add missing cols with None
            for col in db_cols:
                if col not in df.columns:
                    df[col] = None
            
            # Select only DB cols
            df_to_save = df[db_cols]

            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM data_records WHERE file_hash = :h"), 
                    {"h": file_hash}
                )
                df_to_save.to_sql('data_records', conn, if_exists='append', index=False)
                
                # Verify insertion
                result = conn.execute(
                    text("SELECT count(*) FROM data_records WHERE file_hash = :h"),
                    {"h": file_hash}
                ).scalar()
                
            logger.info(f"DB Updated for hash {file_hash}. Inserted: {result} rows.")
        except Exception as db_e:
            logger.error(f"DB Error for {file_hash}: {db_e}")

        # 5. Save Excel
        excel_filename = f"{file_hash}.xlsx"
        excel_path = OUTPUT_FOLDER / excel_filename
        
        # Format JSON for Excel again if needed (or use the already formatted df)
        # Note: df is already modified in place for extra_data check above.
        
        df.to_excel(excel_path, index=False)
        logger.info(f"Excel generated: {excel_path}")

        # Cleanup input PDF
        if os.path.exists(file_path):
            os.remove(file_path)

        return {
            "status": "success", 
            "db_records": len(df),
            "download_filename": excel_filename, 
            "original_name": original_filename  
        }

    except Exception as e:
        logger.error(f"Task Error: {e}", exc_info=True)
        # Retry logic
        raise self.retry(exc=e)