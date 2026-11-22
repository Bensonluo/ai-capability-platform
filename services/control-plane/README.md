# control-plane

AI 能力平台控制面（V1-工程实施方案 §5）：能力注册 / 租户与密钥 / 订阅与配额 / 用量接收与聚合 / 审计 / 网关同步。

## 本地开发

```bash
make setup        # 建 venv 并装依赖（阿里云镜像）
docker compose up -d   # 起 PG16 + Redis7
make test         # pytest（默认 sqlite，无需外部服务）
make serve        # uvicorn :8100，/docs 看 OpenAPI
```

## 结构

- `app/models/` — §4 数据模型（SQLAlchemy 2.0 async；JSONB 在 PG、JSON 在 sqlite 测试）
- `app/services/keys.py` — API key 生成/哈希/Fernet 加密（网关重建用）
- `app/gateway/providers/` — GatewayProvider 抽象（§3.4），V1 实现 ApisixCRDProvider
- `app/usage/` — 用量摄取（event_id 幂等去重）、rollup、对账
- `app/api/` — /api/v1 路由
- `deploy/k8s.yaml` — cap-platform namespace 部署清单

## 约定

- Python 3.12 / ruff + mypy；单文件 ≤400 行
- usage_events 在 PG 上按天分区（Alembic 迁移，V1 后续提交）
- API key 明文只在创建响应里出现一次；库内只存 SHA-256 + Fernet 密文
