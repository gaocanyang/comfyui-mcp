# 需求说明

本文列出 comfyui-mcp 要解决的问题、功能需求、非功能需求、约束和验收标准。
实现见 `comfyui_mcp/__init__.py`，测试见 `tests/`，使用方法见 [README.md](README.md)。

## 1. 目标

ComfyUI 的 HTTP 接口能完成出图的全部步骤，但调用方要自己拼工作流、轮询队列、再取图。
本项目把这些步骤封装成 10 个 MCP 工具，让 OpenCode 等 MCP 客户端里的 AI 助手做到三件事：

1. 一句话出图，并直接看到结果。
2. 需要时自己查节点、拼工作流，跑图生图、视频等自定义流程。
3. 出错时拿到原因和下一步。

范围：单文件服务器，只调用 ComfyUI 自带的 HTTP 接口，不修改 ComfyUI，不安装插件。

## 2. 典型场景

| 场景 | 调用顺序 |
| --- | --- |
| "画一只猫" | `status` → `text_to_image` |
| "有哪些模型" | `status` 或 `list_models` |
| "这类节点怎么用" | `search_nodes` → `get_node_info` |
| "用这张图做图生图" | `upload_image` → `search_nodes`、`get_node_info` → `queue_prompt` |
| 视频等长任务 | `queue_prompt`（`wait=false`）→ `wait_prompt` |
| "停掉当前任务" | `cancel` |

## 3. 功能需求

| 编号 | 需求 | 要点 |
| --- | --- | --- |
| FR-01 | `status` 概览实例 | 返回版本、GPU 与显存、队列、目录、模型数量和可用模板。ComfyUI 未启动时，报错里提示启动 ComfyUI 或修改 `COMFYUI_URL`。 |
| FR-02 | `text_to_image` 一步出图 | 填模板、排队、等待、返回图片，一次调用完成。未指定模板时选第一个模型文件齐全的模板；缺文件时列出缺的是哪个。返回本次用到的 seed 等参数，方便复现。 |
| FR-03 | `list_models` 列模型 | 返回的文件名可以直接填进加载器节点。支持按子串搜索和分页。文件夹名写错时列出合法名称。 |
| FR-04 | `search_nodes` 找节点 | 多个关键词全部匹配才算命中，节点类型名精确匹配的排最前。一次最多返回 100 条。 |
| FR-05 | `get_node_info` 查节点 | 输入按类型整理：字面量给出默认值和范围，COMBO 给出选项，链接类型标明类型名；输出带序号。类型名写错时给出相近的节点名。 |
| FR-06 | `queue_prompt` 提交工作流 | 接收 API 格式工作流。校验失败时逐节点列出原因，类型名写错的节点附上相近的名称。默认等待到结束，并附上生成的图片。ComfyUI 跳过了某些节点时，以警告列出。 |
| FR-07 | `wait_prompt` 继续等待 | 返回内容与 FR-06 相同。超时返回当前状态和队列位置；任务被中断或移除时返回对应状态。 |
| FR-08 | `get_image` 读图 | 读取输出或输入目录里的图片，按最长边缩小后返回。文件不存在或不是图片时报错。 |
| FR-09 | `upload_image` 上传 | 只接受图片扩展名，文件要能被解码，单个不超过 100 MB。返回 `LoadImage` 节点 `image` 输入应填的值。 |
| FR-10 | `cancel` 取消 | 指定 prompt id：运行中则中断，等待中则移除。不指定：中断当前任务并清空等待队列。id 不在队列中时报错。 |
| FR-11 | 模板机制 | `comfyui_mcp/templates/*.json` 是 API 格式工作流，支持 `{{name}}` 占位符，可以用 `{{name\|默认值}}` 写默认值，可带 `_description`。新增模型时加一个文件即可，不用改代码。 |
| FR-12 | 错误信息可操作 | 预期内的失败都以工具错误返回，写明原因和下一步，不返回堆栈。 |

## 4. 非功能需求

| 编号 | 需求 | 要点 |
| --- | --- | --- |
| NR-01 | 兼容性 | 按 ComfyUI 0.46.2 的 HTTP 接口开发，更早的版本未验证。使用 MCP Python SDK 2.x，OpenCode 用默认的协议设置即可连接。Python 3.11+。 |
| NR-02 | 少占上下文 | 单个文本结果控制在约 25,000 字符以内：COMBO 选项最多列 60 个，模型列表分页，过长的节点说明裁剪。单次最多附 4 张图，图片最长边 1024 像素。 |
| NR-03 | 响应速度 | `/object_info` 的响应有数 MB，缓存 10 分钟。等待任务时每秒轮询一次。单次 HTTP 请求默认 30 秒超时，可通过 `COMFYUI_HTTP_TIMEOUT` 调整。 |
| NR-04 | 安全 | 只访问 `COMFYUI_URL` 指定的地址。上传只接受图片扩展名。运行时不向标准输出写任何内容，否则会破坏 stdio 传输。`cancel` 标记为破坏性操作，客户端可据此请求用户确认。 |
| NR-05 | 可测试 | 没有显卡和模型也能跑完全部测试。 |

## 5. 约束

- 运行依赖：`mcp`、`httpx2`、`pillow`。开发依赖：`pytest`。
- 输出里的 `path` 字段要同时满足两个条件才有值：ComfyUI 与本服务器运行在同一台机器，且 ComfyUI 的启动参数给出了目录。
- 出图效果取决于模板。`sd_checkpoint` 适用于 SD1.5、SDXL、SD3 这类整合 checkpoint。`z_image_turbo` 的节点和参数与 ComfyUI 0.46 的默认工作流一致。

## 6. 验收标准

### 6.1 自动化测试

`uv run pytest` 全部通过，目前 13 项：

| 测试 | 覆盖的需求 |
| --- | --- |
| `test_status_summarises_the_instance` | FR-01 |
| `test_unreachable_comfyui_returns_a_hint` | FR-01、FR-12 |
| `test_list_models_pages_searches_and_names_valid_folders` | FR-03 |
| `test_search_nodes_ranks_and_get_node_info_normalises` | FR-04、FR-05 |
| `test_queue_prompt_reports_validation_errors_without_queueing` | FR-06、FR-12 |
| `test_queue_prompt_waits_and_attaches_images` | FR-06、FR-07、FR-08 |
| `test_queue_prompt_warns_about_skipped_nodes` | FR-06 |
| `test_queue_prompt_reports_execution_errors` | FR-06、FR-12 |
| `test_timeout_then_cancel` | FR-07、FR-10 |
| `test_cancel_everything` | FR-10 |
| `test_text_to_image_fills_a_template` | FR-02、FR-11 |
| `test_text_to_image_picks_a_template_or_explains_what_is_missing` | FR-02、FR-12 |
| `test_upload_image` | FR-09 |

### 6.2 真机验收

自动化测试用的是模拟的 ComfyUI。下面几项需要一台运行中的 ComfyUI，并装好某个模板需要的模型；
查询类接口和工作流校验已在 ComfyUI 0.46.2 上检查过，出图主流程还没有在真机上完整跑过。在 OpenCode 里依次检查：

1. `comfyui-mcp_status` 返回 ComfyUI 版本、显卡、模型数量和模板列表。
2. 让助手"画一只猫"，`comfyui-mcp_text_to_image` 返回图片，助手能看到并描述它。
3. 让助手上传一张本地图并跑图生图，`comfyui-mcp_queue_prompt` 返回结果。
4. 提交一个节点名写错的工作流，报错里列出写错的节点名和建议的正确名称。
5. 关闭 ComfyUI 后调用 `comfyui-mcp_status`，报错里提示启动 ComfyUI。

## 7. 不在范围内

- 把界面格式的工作流转换成 API 格式，或提供可视化的工作流编辑。
- 下载模型，管理自定义节点。
- 通过 WebSocket 推送实时进度。
- 在一次调用里串联多个工作流，例如自动放大或自动重试。