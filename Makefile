# 常用命令。需要 python3.10+；学习中心前端另需 node 20+。
.PHONY: setup test test-bot test-customization test-learning run-customization run-learning
PY ?= python3
export PYTHONPATH := $(CURDIR)/packages/dms_core

setup:            ## 安装三个应用的开发依赖
	$(PY) -m pip install -r apps/staff-ops-bot/requirements.txt -r apps/learning-center/backend/requirements.txt

test: test-bot test-customization test-learning   ## 全部测试

test-bot:
	cd apps/staff-ops-bot && $(PY) -m pytest -q
test-customization:
	cd apps/dms-customization && $(PY) -m pytest -q
test-learning:
	cd apps/learning-center/backend && $(PY) -m pytest -q

run-customization:      ## 演示数据，http://127.0.0.1:8000
	apps/dms-customization/run.sh
run-learning:     ## http://127.0.0.1:8001
	apps/learning-center/run.sh
