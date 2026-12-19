# 第三方组件与许可证说明（THIRD_PARTY_NOTICES）

> 本 Demo 使用了以下开源组件与第三方 API，**来源如实声明，不冒充自研**。许可证结论均来自对官方仓库 LICENSE 的核对（2026-12-19）；未核验的条目已醒目标注，不把未核验结论当事实。

## 1. 知识库底座

| 组件 | 来源 | 版本 | 许可证 | 核验方式/备注 |
|---|---|---|---|---|
| FastGPT | GitHub `labring/FastGPT`，官网 doc.fastgpt.cn | **v4.18.3**（官方部署脚本 main 线固定 tag） | **Apache License 2.0 + 附加条件**（FastGPT Open Source License） | 已读 `base-stacks/FastGPT/LICENSE`（22 行有效内容）：①允许商业化；②未经书面授权不得用其源码运营类似的多租户 SaaS；③**不得移除/修改控制台中的 LOGO 与版权信息**；④贡献者条款；⑤其余遵循 Apache 2.0。另有外观专利声明。已在 `base-stacks/fastgpt-run` 独立目录部署，未把底座源码复制/混入自研目录。 |
| FastGPT 部署栈其余镜像 | mongo 8.3.17、redis 7.2-alpine、rustfs 1.0.4、pgvector 0.8.7-pg18、aiproxy v0.8.1、opensandbox、plugin v1.3.1、code-sandbox v5.0.2 等 | 见 `base-stacks/fastgpt-run/docker-compose.yml` | 各自上游许可证（MongoDB SSPL/其他、Redis、RustFS Apache-2.0、PostgreSQL、FastGPT 关联组件）**未逐一核验** | 仅作为 FastGPT 官方模板依赖运行，未修改 |

## 2. 自研薄层依赖（Python）

| 包 | 用途 | 许可证（PyPI 标注，未逐份读 LICENSE 全文） |
|---|---|---|
| FastAPI / Uvicorn / Starlette / Pydantic | Web 服务与数据模型 | MIT / BSD / MIT |
| httpx | HTTP 客户端（LLM/Embedding/Rerank 调用） | BSD-3-Clause |
| python-docx | DOCX 解析 | MIT |
| PyMuPDF | PDF 解析、表格识别、页面渲染 | AGPL-3.0（商业使用需注意） |
| Pillow | 图片读取 | MIT-CMU |
| numpy | 向量运算 | BSD-3-Clause |
| rank-bm25 | BM25 关键词检索 | Apache-2.0 |
| jieba | 中文分词 | MIT |
| RapidOCR (`rapidocr-onnxruntime`) + onnxruntime + OpenCV | 本地 OCR | Apache-2.0 / MIT / Apache-2.0 |
| pytest | 测试（仅开发） | MIT |

> 备注：PyMuPDF 为 AGPL-3.0，若客户将其用于对外分发/网络服务须评估合规，或改用 pypdf/pdfplumber 等替代（未替换）。

## 3. 自研薄层依赖（前端）

| 包 | 用途 | 许可证 |
|---|---|---|
| Vue 3、Vite、@vitejs/plugin-vue、TypeScript、vue-tsc | 前端框架与构建 | MIT / MIT / MIT / Apache-2.0 / MIT |

## 4. 第三方模型与 API（非本项目代码，按服务条款使用）

| 服务 | 模型 | 用途 | 说明 |
|---|---|---|---|
| 硅基流动 SiliconFlow（api.siliconflow.cn） | `BAAI/bge-m3`（MIT 开源模型）、`BAAI/bge-reranker-v2-m3` | Embedding / Rerank | 当前为定价页「免费」模型，受固定限流；文档片段会发送至该第三方云服务。正式上线若客户要求数据不出内网应换本地模型。 |
| 当前环境 OpenAI 兼容接口（cc.midlight.top/v1） | `gpt-6-sol` | 结构化问答生成与校验重试 | 沿用 WorkBuddy 环境提供的接口与 Key，仅限本机 Demo，正式环境须换客户自有 Key。 |

## 5. 声明

- FastGPT 为开源第三方软件，本项目仅按 Apache 2.0 + 附加条款使用其未修改的官方发行镜像；自研部分仅为薄层前后端。
- 本 Demo **未使用** RAGFlow（未部署、未测试）。
- 模型输出不构成任何商业承诺；许可证最终解释以各项目官方文本为准，正式交付前建议法务复核，尤其是 PyMuPDF（AGPL）与 FastGPT 附加条款（LOGO 保留、禁未授权 SaaS 化）。
