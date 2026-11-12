# 使用 make 执行 django-helpdesk 测试和开发任务的快捷入口。
#
# 将 django-helpdesk 作为库安装时，
# 请参考 INSTALL 及 docs/ 中的文档。
#
# 项目开发说明，
# 请参考 CONTRIBUTING.rst。
UV = uv
PIP = pip3
TOX = tox


REQUIRED_BINS := node
$(foreach bin,$(REQUIRED_BINS),\
    $(if $(shell command -v $(bin) 2> /dev/null),,$(error Please install: `$(bin)`)))

#: help - 显示可调用的任务。
.PHONY: help
help:
	@echo "django-helpdesk make shortcuts"
	@echo "Here are available targets:"
	@egrep -o "^#: (.+)" [Mm]akefile  | sed 's/#: /* /'


#: develop - 安装 Python 3 开发所需的最少工具。
.PHONY: develop
develop:
	$(UV) venv
	$(UV) sync --dev --group test
	$(UV) tool install pre-commit --with pre-commit-uv --force-reinstall
	pre-commit install

#: sync - 按项目配置同步环境。
.PHONY: sync
sync:
	$(UV) sync --dev --group test


#: clean - 清理临时文件。
.PHONY: clean
clean:
	find . -name "*.pyc" -delete
	find . -name '*.pyo' -delete
	find . -name "__pycache__" -delete


#: distclean - 删除本地构建产物，例如 *.egg-info。
.PHONY: distclean
distclean: clean
	rm -rf *.egg
	rm -rf *.egg-info
	rm -rf helpdesk/attachments
	# 删除 Django 创建的数据库。
	rm -f demodesk/*.sqlite3
	find $(STATIC_DIR) -mindepth 1 -maxdepth 1 ! -name 'flot' ! -name 'README.md' ! -name 'flot-tooltip' ! -name 'morrisjs' ! -name 'timeline3' -exec rm -rf {} +


#: maintainer-clean - 删除大部分可重新生成的内容。
.PHONY: maintainer-clean
maintainer-clean: distclean
	rm -rf build/
	rm -rf dist/
	rm -rf .tox/


#: test - 运行测试集。
.PHONY: test
test:
	$(UV) run quicktest.py


#: format - 运行 PEP 8 格式化器。
.PHONY: format
format:
	uv tool run ruff check --fix # Fix linting errors
	uv tool run ruff format # fix formatting errors


#: checkformat - 按项目配置检查格式。
.PHONY: checkformat
checkformat:
	uv tool run ruff check # linting check
	uv tool run ruff format --check # format check


#: documentation - 构建 Sphinx、README 等文档。
.PHONY: documentation
documentation: sphinx readme


#: sphinx - 构建 docs 中的 Sphinx 文档。
.PHONY: sphinx
sphinx:
	$(TOX) -e sphinx


#: readme - 构建 README、CONTRIBUTING 等独立文档。
.PHONY: readme
readme:
	$(TOX) -e readme


#: demo - 使用 Python 3 初始化演示项目。
# 需设置 PYTHONPATH 前缀，因为项目目录不在默认搜索路径中。
.PHONY: demo
demo:
	yarn install
	make static-vendor
	uv  sync --dev --group test
	uv run manage.py migrate --noinput
	# 加载初始数据。
	uv run manage.py loaddata emailtemplate.json
	# 原始演示数据中的 admin 账号密码为 Pa33w0rd；仅描述演示配置。
	uv run manage.py loaddata demo.json


#: rundemo - 使用 Python 3 启动演示服务器。
.PHONY: rundemo
rundemo: demo
	uv run manage.py runserver 8080

#: migrations - 为项目生成 Django 迁移。
.PHONY: migrations
migrations: demo
	uv run manage.py makemigrations


#: release - 创建版本标签并发布至 PyPI。
.PHONY: release
release:
	$(TOX) -e release

# Yarn 包管理器。
STATIC_DIR := src/helpdesk/static/helpdesk/vendor


# 使用 jq 读取 package.json 顶层 dependencies 的键。
# tr 将换行转为空格，供 Make 使用。

VENDORS := $(shell node get_deps.js | tr '\n[],' ' ')

.PHONY: static-vendor setup-vendor-dirs
static-vendor: setup-vendor-dirs $(addprefix $(STATIC_DIR)/,$(VENDORS))
	@echo "Static vendor copy complete for: $(VENDORS)"

# 创建基础 vendor 目录的目标。
setup-vendor-dirs:
	@mkdir -p $(STATIC_DIR)

# 为各第三方资源定义复制模式规则。
# 此规则应用于 VENDORS 变量列出的每个依赖。
# TODO：可尝试用 node -p "require.resolve('PACKAGE')" 定位资源。
$(STATIC_DIR)/%:
	@VENDOR_NAME=$*; \
	DEST_DIR=$(STATIC_DIR)/$$VENDOR_NAME; \
	SRC_DIR=node_modules/$$VENDOR_NAME; \
	DATATABLES_DIR=$(STATIC_DIR)/datatables; \
	echo "Processing vendor: $$VENDOR_NAME"; \
	\
	if [ ! -d "$$SRC_DIR" ]; then \
		echo "  -> ERROR: $$SRC_DIR not found. Run 'yarn install' first."; \
		exit 1; \
	fi; \
	\
	echo "  -> for $$VENDOR_NAME"; \
	rm -rf $$DEST_DIR; \
	mkdir -p $$DEST_DIR; \
	if [ "$$VENDOR_NAME" = "datatables" ]; then \
		if [ -d "$$SRC_DIR/media" ]; then \
			cp -r $$SRC_DIR/media/* $$DEST_DIR/; \
		fi; \
	elif echo "$$VENDOR_NAME" | grep -q "datatables"; then \
		echo "  -> [CASE: datatables] Matched! Copying JS/CSS..."; \
		mkdir -p $$DATATABLES_DIR/js $$DATATABLES_DIR/css $$DATATABLES_DIR/images; \
		if [ -d "$$SRC_DIR/js" ]; then \
			cp $$SRC_DIR/js/*.js $$DATATABLES_DIR/js/ 2>/dev/null || true; \
		fi; \
		if [ -d "$$SRC_DIR/css" ]; then \
			cp $$SRC_DIR/css/*.css $$DATATABLES_DIR/css/ 2>/dev/null || true; \
		fi; \
		if [ -d "$$SRC_DIR/images" ]; then \
			cp $$SRC_DIR/images/* $$DATATABLES_DIR/images/ 2>/dev/null || true; \
		fi; \
		rm -rf $$DEST_DIR; \
	elif [ -d "$$SRC_DIR/dist" ]; then \
		echo "  -> Copying 'dist' folder..."; \
		if [ "$$VENDOR_NAME" = "jquery-ui" ]; then \
			echo "  -> Copying 'themes' folder..."; \
			cp -r $$SRC_DIR/dist/themes/base/* $$DEST_DIR/; \
		elif [ "$$VENDOR_NAME" = "metismenu" ]; then \
			DEST_DIR=$(STATIC_DIR)/metisMenu; \
			mkdir -p $$DEST_DIR; \
		fi; \
		cp -r $$SRC_DIR/dist/* $$DEST_DIR/; \
		if [ "$$VENDOR_NAME" = "jquery-easing" ]; then \
			for f in $$DEST_DIR/*.js*; do \
				mv "$$f" "$$(echo "$$f" | sed -E 's/\.([0-9]+\.[0-9]+)\.umd/.umd/; s/\.umd//')" ; \
			done; \
		fi; \
	elif [ -d "$$SRC_DIR/umd" ]; then \
		echo "  -> Copying 'umd' folder..."; \
		cp -r $$SRC_DIR/umd $$DEST_DIR/; \
	elif ls $$SRC_DIR/*.min.js >/dev/null 2>&1; then \
		echo "  -> Copying root-level files (*.min.js only)..."; \
		cp $$SRC_DIR/*.min.js $$DEST_DIR/; \
	elif [ -d "$$SRC_DIR/js" ]; then \
		echo "  -> Copying js/* and cs/* ..."; \
		cp -r $$SRC_DIR/js $$DEST_DIR/; \
		if [ -d "$$SRC_DIR/css" ]; then \
			cp -r $$SRC_DIR/css $$DEST_DIR/; \
		fi ;\
		if [ -d "$$SRC_DIR/webfonts" ]; then \
			cp -r $$SRC_DIR/webfonts $$DEST_DIR/; \
		fi ;\
	else \
		echo "  -> WARNING: No standard dist folder found."; \
		find $SRC_DIR -maxdepth 1 -type f \( -name "*.js" -o -name "*.css" -o -name "*.map" \) -exec cp {} $DEST_DIR/ \; 2>/dev/null || true; \
	fi \



