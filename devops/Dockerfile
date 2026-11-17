FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY . /app
RUN python -m pip install --no-cache-dir "Django==5.2.18" -e ".[enterprise]" mock
ENV DJANGO_SETTINGS_MODULE=demodesk.config.runtime_settings
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000", "--noreload"]

# 使用项目声明的完整测试依赖，在独立PostgreSQL测试库运行回归。
RUN python -c "import tomllib; from pathlib import Path; deps=tomllib.loads(Path('pyproject.toml').read_text())['dependency-groups']['test']; Path('/tmp/test-requirements.txt').write_text('\n'.join(deps))" && python -m pip install --no-cache-dir -r /tmp/test-requirements.txt
