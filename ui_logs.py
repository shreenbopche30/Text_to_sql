import logging
from collections import deque

LOG_BUFFER = deque(maxlen=500)

class UILogHandler(logging.Handler):
    def emit(self, record):
        msg = self.format(record)
        LOG_BUFFER.append(msg)
