import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 测试不需要真实密钥；必须在 import core 之前设置。
# load_dotenv() 默认不覆盖已存在的环境变量，所以这里会优先使用 test-key。
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")
os.environ.setdefault("SILICONFLOW_API_KEY", "sk-test")

# 模块级路径在 import 时解析：把测试期间产生的任务/记忆/checkpoint 都放进临时目录，
# 避免污染项目根目录。这里强制覆盖，避免开发者环境变量把测试写到真实数据上。
_TEST_RUNTIME = tempfile.mkdtemp(prefix="personal-agent-tests-")
os.environ["TASK_DB_PATH"] = os.path.join(_TEST_RUNTIME, "tasks.sqlite")
os.environ["MEMORY_DB_PATH"] = os.path.join(_TEST_RUNTIME, "memory.sqlite")
os.environ["CHECKPOINT_DB_PATH"] = os.path.join(_TEST_RUNTIME, "checkpoints.sqlite")
atexit.register(lambda: shutil.rmtree(_TEST_RUNTIME, ignore_errors=True))
