-- - Cấu trúc bảng cho môi trường Local
CREATE TABLE IF NOT EXISTS data_records (
    id SERIAL PRIMARY KEY,
    
    -- CỘT CHÍNH 
    ma_so VARCHAR(100),            
    ten_khach_hang TEXT,
    dia_chi TEXT,
    so_tien DECIMAL(18, 0),        
    so_lao_dong INTEGER,
    so_thang_no DECIMAL(10, 2),
    
    -- METADATA
    province_name VARCHAR(100),    
    report_period VARCHAR(50),
    file_hash VARCHAR(32),     
    source_file VARCHAR(255),      
    group_context VARCHAR(255),
    currency_unit VARCHAR(50),
    
    -- extra
    extra_data JSONB,              
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_extra_data ON data_records USING GIN (extra_data);
CREATE INDEX IF NOT EXISTS idx_ma_so ON data_records(ma_so);
CREATE INDEX IF NOT EXISTS idx_ten_khach_hang ON data_records(ten_khach_hang);
CREATE INDEX IF NOT EXISTS idx_file_hash ON data_records(file_hash);