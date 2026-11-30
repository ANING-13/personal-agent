import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 测试不需要真实密钥；必须在 import core 之前设置。
# load_dotenv() 默认不覆盖已存在的环境变量，所以这里会优先使用 test-key。
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")
os.environ.setdefault("SILICONFLOW_API_KEY", "sk-test")
