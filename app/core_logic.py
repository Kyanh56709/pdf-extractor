import os
import shutil
import json
import re
import pandas as pd
import pdfplumber
from typing import Optional, List
from fastapi import FastAPI, UploadFile, File, Header, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from google import genai
from google.genai import types
from dotenv import load_dotenv
from thefuzz import process, fuzz
import logging

logger = logging.getLogger(__name__)


MODEL_NAME = "gemini-flash-lite-latest"


CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config", "schema_config.json")

def load_schema_config():
    """Load schema from JSON config file"""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading schema config: {e}. Using default.")
        return {
             'ma_so': ['MÃ ĐƠN VỊ', 'MÃ SỐ', 'SỐ SỔ'],
             'ten_khach_hang': ['TÊN ĐƠN VỊ', 'TÊN DOANH NGHIỆP', 'HỌ TÊN'],
             'dia_chi': ['ĐỊA CHỈ'],
             'so_tien': ['SỐ TIỀN', 'TỔNG NỢ'],
             'so_lao_dong': ['SỐ LAO ĐỘNG'],
             'so_thang_no': ['SỐ THÁNG'] 
        }



class RobustTableProcessor:
    def __init__(self, target_schema, metadata_context=None):
        self.target_schema = target_schema
        self.metadata = metadata_context or {}
        
        self.current_group_context = None   
        self.cached_headers = None          
        self.cached_mapping = None
        self.cached_extra_indices = None    

    def _clean_cell(self, val):
        if pd.isna(val) or val is None: return ""
        return str(val).replace('\n', ' ').strip()

    def generate_fake_id(self, name):
        import hashlib
        if not name: return None
        clean_name = str(name).strip().lower()
        hash_object = hashlib.md5(clean_name.encode())
        return f"AUTO_{hash_object.hexdigest()[:8].upper()}"

    def flatten_header_rows(self, raw_table):
        if not raw_table: return [], 0
        
        data_start_idx = 0
        found_index_row = False
        
        for i, row in enumerate(raw_table[:8]):
            row_text = " ".join([str(x) for x in row if x])
            if re.search(r'\(\d+\)', row_text): 
                data_start_idx = i + 1
                found_index_row = True
                break
        
        if not found_index_row:
           
            data_start_idx = 1
            if sum(1 for x in raw_table[0] if not x) > len(raw_table[0])/2:
                data_start_idx = 2

        header_limit = data_start_idx - 1 if found_index_row else data_start_idx
        header_rows = raw_table[:header_limit]

        if not header_rows: return [], data_start_idx

        df_header = pd.DataFrame(header_rows)
        df_header = df_header.ffill(axis=1) 
        
        flat_headers = []
        for c in range(df_header.shape[1]):
            parts = []
            for r in range(df_header.shape[0]):
                val = self._clean_cell(df_header.iloc[r, c])
                if val: parts.append(val)
            
            dedup_parts = []
            for p in parts:
                if not dedup_parts or dedup_parts[-1] != p:
                    dedup_parts.append(p)
            
            header_name = " - ".join(dedup_parts).upper()
            flat_headers.append(header_name)

        return flat_headers, data_start_idx

    def map_columns(self, flat_headers):
        mapping = {}
        mapped_indices = []
        for idx, header in enumerate(flat_headers):
            best_match = None
            best_score = 0
            for key, keywords in self.target_schema.items():
                match, score = process.extractOne(header, keywords, scorer=fuzz.token_set_ratio)
                if score >= 80 and score > best_score:
                    best_score = score
                    best_match = key
            
            if best_match and best_match not in mapping.values():
                mapping[idx] = best_match
                mapped_indices.append(idx)
        
        extra = [i for i in range(len(flat_headers)) if i not in mapped_indices]
        return mapping, extra

    def is_continuation_row(self, row):
        """
        Kiểm tra nhanh xem dòng này có phải là Data hay Header.
        Logic: Nếu dòng chứa các từ khóa Header -> False.
               Nếu không -> Khả năng cao là Data nối tiếp.
        """
        row_text = " ".join([str(x) for x in row if x]).upper()
        header_keywords = ['STT', 'SỐ TT', 'TÊN ĐƠN VỊ', 'MÃ SỐ', 'BHXH', 'BHYT', 'SỐ TIỀN', '(1)', '(2)']
        
        if any(k in row_text for k in header_keywords):
            return False
            
        return True

    def process_raw_table(self, raw_table):
        if not raw_table or len(raw_table) < 1: return []

        headers = []
        mapping = {}
        extra_indices = []
        data_start = 0

        is_continuation_page = False
        
        if self.cached_mapping and len(raw_table) > 0:
            if self.is_continuation_row(raw_table[0]):
                logger.info("Detected Continuation Page (No Header) -> Using Cached Schema")
                headers = self.cached_headers
                mapping = self.cached_mapping
                extra_indices = self.cached_extra_indices
                data_start = 0 
                is_continuation_page = True

        if not is_continuation_page:
            current_headers, header_rows_count = self.flatten_header_rows(raw_table)
            current_mapping, current_extra = self.map_columns(current_headers)
            
            # Nếu tìm được mapping tốt -> Lưu cache
            if len(current_mapping) > 0:
                headers = current_headers
                mapping = current_mapping
                extra_indices = current_extra
                data_start = header_rows_count
                
                # Update Cache
                self.cached_headers = headers
                self.cached_mapping = mapping
                self.cached_extra_indices = extra_indices
            
            # Nếu không tìm được header nhưng có cache cũ (trường hợp bảng xấu) -> Fallback về cache
            elif self.cached_mapping:
                 headers = self.cached_headers
                 mapping = self.cached_mapping
                 extra_indices = self.cached_extra_indices
                 data_start = 0 # Fallback thì quét từ đầu

        records = []
        metric_cols = [idx for idx, field in mapping.items() if field in ['so_tien', 'so_lao_dong', 'so_thang_no']]

        # --- GIAI ĐOẠN 2: QUÉT DỮ LIỆU ---
        for row in raw_table[data_start:]:
            row_clean = [self._clean_cell(x) for x in row]
            row_text_all = " ".join(row_clean).strip()
            
            if not row_text_all: continue
            
            # Skip dòng chỉ số trang (chỉ có 1 số đứng một mình)
            if re.match(r'^[\(\)\d\s\.]+$', row_text_all) and len(row_text_all) < 5: continue

            # Logic Header nhóm/Lặp lại (như cũ)
            is_strong_header_pattern = re.search(r'^(\d+|[IVX]+)(\.|\))\s+[A-Za-zÀ-ỹ]', row_text_all)
            is_keyword_header = any(x in row_text_all.lower() for x in ["văn phòng bhxh", "bảo hiểm xã hội", "tổng cộng"])
            
            has_metric_data = False
            for idx in metric_cols:
                if idx < len(row_clean):
                    val = row_clean[idx]
                    # Check kỹ hơn: Phải là số và độ dài > 1
                    if re.search(r'\d', val) and len(val.replace('.', '').replace(',', '')) > 1: 
                        has_metric_data = True
                        break
            
            # Nếu là header nhóm
            if is_strong_header_pattern or is_keyword_header or (not has_metric_data and len(row_text_all) > 10):
                self.current_group_context = row_text_all
                continue

            # TẠO RECORD
            item = {k: None for k in self.target_schema.keys()}
            item.update({
                "source_file": self.metadata.get('source_file'),
                "province_name": self.metadata.get('province_name'),
                "report_period": self.metadata.get('report_period'),
                "currency_unit": self.metadata.get('currency_unit'),
                "group_context": self.current_group_context,
                "extra_data": {}
            })

            has_content = False
            for idx, field in mapping.items():
                if idx < len(row): 
                    val = row[idx]
                    item[field] = val
                    if val: has_content = True

            for idx in extra_indices:
                if idx < len(row):
                    val = self._clean_cell(row[idx])
                    if val:
                        h_name = headers[idx] if idx < len(headers) else f"Col_{idx}"
                        item["extra_data"][h_name] = val

            if has_content:
                # Bỏ qua dòng trùng với group context
                if item.get('ten_khach_hang') == self.current_group_context:
                    continue
                
                # Check tên KH để sinh ID
                if not item.get('ma_so') and item.get('ten_khach_hang'):
                     item['ma_so'] = self.generate_fake_id(item['ten_khach_hang'])
                     item['extra_data']['is_generated_id'] = True

                if item.get('ma_so'):
                    records.append(item)

        return records



def get_gemini_client_dynamic(user_header_key: str = None):
    final_key = user_header_key
    if not final_key:
        final_key = os.getenv("GEMINI_API_KEY")
    
    if not final_key:
        raise HTTPException(status_code=400, detail="Missing API Key.")
        
    return genai.Client(api_key=final_key)

def get_gemini_metadata(client, text_content):
    """
    Trích xuất metadata bằng Gemini với Prompt chặt chẽ về ngày tháng.
    """
    if not client or not text_content: return {}
    
    prompt = f"""
    Bạn là chuyên gia xử lý dữ liệu hành chính Việt Nam.
    Nhiệm vụ: Trích xuất thông tin ngữ cảnh từ đoạn văn bản header báo cáo công nợ/bảo hiểm sau đây.
    
    Yêu cầu Output JSON với các trường:
    - province_name (string|null): Tên Tỉnh/Thành phố quản lý (Ví dụ: "Bắc Ninh", "Hà Nội"). Bỏ qua "Việt Nam".
    
    - report_period (string|null): Kỳ hạn hoặc ngày chốt số liệu. 
      Yêu cầu bắt buộc: Chuyển đổi về định dạng "DD/MM/YYYY" (ví dụ: 31/12/2024) nếu có đủ ngày tháng năm.
      Nếu chỉ có tháng và năm, chuyển đổi về định dạng "MM/YYYY" (ví dụ: 11/2024).
      Nếu không tìm thấy, trả về null.

    - currency_unit (string|null): Đơn vị tiền tệ nếu có (VD: "Đồng", "Nghìn đồng", "Triệu đồng").

    Văn bản input:
    ---
    {text_content}
    ---
    """
    try:
        res = client.models.generate_content(
            model=MODEL_NAME, 
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json")
        )
        return json.loads(res.text)
    except Exception as e: 
        logger.error(f"Gemini Error: {e}")
        return {}

def extract_data_from_pdf(pdf_path, api_key):
    """
    Hàm chính được Worker gọi. 
    Nhận vào path và key -> Trả về List Dict data.
    """
    client = genai.Client(api_key=api_key)
    all_records = []
    
    with pdfplumber.open(pdf_path) as pdf:
        if not pdf.pages: return []
        
        first_text = pdf.pages[0].extract_text() or ""
        metadata = get_gemini_metadata(client, first_text)
        metadata['source_file'] = os.path.basename(pdf_path)
        
        target_schema = load_schema_config()
        processor = RobustTableProcessor(target_schema, metadata)
        
        for i, page in enumerate(pdf.pages):
            
            vertical_lines = page.lines
            explicit_h_lines = []
            
            if vertical_lines:
                min_top = min([l['top'] for l in vertical_lines])
                max_bottom = max([l['bottom'] for l in vertical_lines])
                
                explicit_h_lines = [min_top, max_bottom]

            # 2. Settings tối ưu
            table_settings = {
                "vertical_strategy": "lines", 
                "horizontal_strategy": "lines",

                "snap_tolerance": 5,   
                "join_tolerance": 5,
                
                "intersection_y_tolerance": 10,
                
                "explicit_horizontal_lines": explicit_h_lines
            }
            
            table = page.extract_table(table_settings)
            
            if not table:
                print(f"   ⚠️ Page {i+1}: Lines strategy failed, switching to text strategy...")
                table = page.extract_table({
                    "vertical_strategy": "lines", 
                    "horizontal_strategy": "text", 
                    "snap_tolerance": 5,
                })

            if table:
                records = processor.process_raw_table(table)
                all_records.extend(records)

    return all_records

