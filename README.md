# 考古发掘资料管理系统

考古学家、发掘技师和文物修复师共同管理考古发掘探方，记录出土遗物遗存，鉴定修复后按发掘规程编制报告归档。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 遗址登记 | `site_register` | 遗址档案 | 遗址编号、遗址名称、所属年代 |
| 探方布设 | `trench_layout` | 探方档案 | 探方编号、所属遗址、边长尺寸 |
| 地层记录 | `stratum_record` | 地层档案 | 所属探方、层位编号、土层描述 |
| 遗物登记 | `artifact_register` | 遗物档案 | 遗物编号、出土地点、出土层位 |
| 遗迹记录 | `feature_record` | 遗迹档案 | 遗迹编号、所属探方、遗迹类型 |
| 摄影记录 | `photography_log` | 照片档案 | 拍摄对象、拍摄类型、拍摄角度 |
| 绘图档案 | `drawing_archive` | 绘图记录 | 绘图编号、绘图对象、绘图类型 |
| 土样采集 | `soil_sample_tag` | 土样档案 | 样品编号、取样探方、取样层位 |
| 测年鉴定 | `dating_test` | 测年记录 | 送检样品、测年方法、测年结果 |
| 文物修复 | `restoration_record` | 修复档案 | 修复对象、病害类型、修复方法 |
| 保存环境 | `conservation_env` | 环境记录 | 保存空间、温度读数、湿度读数 |
| 陶器类型学 | `ceramic_typology` | 类型记录 | 器物编号、器型类型、纹饰描述 |
| 发掘日志 | `daily_journal` | 日志档案 | 发掘日期、所属探方、工作内容 |
| 测绘记录 | `survey_mapping` | 测绘数据 | 测绘对象、测绘方法、控制点数量 |
| 田野报告 | `field_report` | 报告档案 | 报告编号、所属遗址、报告章节 |
| 学术论文 | `academic_paper` | 论文档案 | 论文标题、研究遗址、作者团队 |
| 合作团队 | `cooperation_team` | 团队档案 | 团队名称、所属机构、参与人员 |
| 公众传播 | `public_outreach` | 传播资料 | 资料名称、传播主题、目标受众 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 控制点版次与绘图归档（独立领域）

针对"测绘记录不持久化会影响点位勘误"的问题，新增与 18 个通用模块物理隔离的领域包
`backend/app/geodetic/`，使用独立 SQLite 库（默认 `backend/runtime/geodetic_control.sqlite3`，
可用环境变量 `GEODETIC_DB` 覆盖），前端入口为侧边栏「控制点版次」（路由 `/geodetic`）。

领域规则：

1. **版次持久化**：每个控制点保存逐版坐标（`point_versions`），用全局 `current_edition`
   串起生效顺序；服务重启后从库文件恢复全部版次、勘误、交接和受理结果。
2. **勘误幂等**：`POST /api/geodetic/errata` 必须带 `request_id`，幂等台账与勘误写入在
   同一事务提交；同一请求号重发只回放原回执（`replayed=true`），控制点不会被多移动一次。
3. **图框一致性**：`POST /api/geodetic/drawings` 校验图框内每个控制点的坐标与声明
   `basis_edition` 登记坐标逐点一致。旧坐标、修正量、实测误差混搭的图框返回 409，
   并在同一事务写入 `rejected` 拒收记录留痕，不能形成有效图框。
4. **旧受理保留 + 补图依据**：旧版次图件仍会受理（`accepted`），但勘误落地后自动置为
   不可发布并**追加**重绘通知，原受理时间和版次快照不改写；重绘队列见
   `GET /api/geodetic/drawings/redraw-queue`。
5. **交接追认**：`POST /api/geodetic/handovers`（`retroactive=true`）登记对旧成果和
   修订依据的追认，并回写到对应坐标版；图件声明 `handover_id` 时还要核对交接版次一致。
6. **偏移复算**：`GET /api/geodetic/drawings/{archive_no}/offsets` 按受理版次与当前版次
   逐点复算 ΔE/ΔN/ΔH，旧比例图的比例和点位依据随时可重算。

主要接口（前缀 `/api/geodetic`）：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/state`、`/points/{code}/versions` | 当前版次与控制点版次链 |
| POST | `/handovers` | 登记/追认旧成果交接 |
| POST | `/errata` | 幂等登记并应用勘误 |
| GET | `/errata` | 勘误台账 |
| POST | `/drawings` | 提交比例图归档（含版次校验） |
| GET | `/drawings`、`/drawings/redraw-queue` | 归档清单与重绘队列 |
| GET | `/drawings/{archive_no}/offsets` | 偏移与图框依据复算 |
| GET | `/events` | 领域事件审计流 |
| POST | `/test/crash-after-commit?request_id=...` | 演练：事务落盘后模拟重启（生产环境关闭） |

M07 场景复现（单测 `app/tests/test_geodetic.py` 已覆盖，可用 `make test-backend` 运行）：
登记交接 → 按版次 1 提交旧比例图并受理 → 布防崩溃钩子后送达 M07 北坐标 +0.3m 勘误
（事务已提交、回执 503）→ 重启服务 → 重发同一勘误得到幂等回执且 M07 仅移动一次 →
旧受理进入重绘队列、受理结果保留 → 混搭图框被拒收留痕 → 按版次 2 新点位提交的图可发布 →
两次归档均可复算偏移与图框依据。
