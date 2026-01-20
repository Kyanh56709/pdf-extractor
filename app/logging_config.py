import logging
from pythonjsonlogger import jsonlogger

def setup_logging():
    logger = logging.getLogger()
    
    # Remove default handlers to avoid duplicate logs
    if logger.handlers:
        logger.handlers = []

    logHandler = logging.StreamHandler()
    
    # Custom format with JSON
    formatter = jsonlogger.JsonFormatter(
        '%(asctime)s %(levelname)s %(name)s %(message)s %(module)s %(funcName)s'
    )
    logHandler.setFormatter(formatter)
    
    logger.addHandler(logHandler)
    logger.setLevel(logging.INFO)
    
    # Mute noisy libraries if needed
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    
    return logger
