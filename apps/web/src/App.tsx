import {Timeline} from "./Timeline"
import {apiFetch} from "./localApi"
import {forgetWorkspace} from "./workspaceStore"

import { useEffect, useState } from "react";
import { SettingWorkspace } from "./SettingWorkspace";
import "./App.css";
import {LibraryIndex,ProjectWriting,type Recent} from "./Warehouse"
import { Studio, Rail, WarehouseSettings } from "./Studio";

export interface Project {
  id: number;
  name: string;
  description: string;
  status: string;
  created_at: string;
  updated_at: string;
  deleted_at?: string | null;
}

const API_BASE_URL = "http://127.0.0.1:8000";

const navigation = [
  { icon: "⌂", label: "作品总览" },
  { icon: "◈", label: "世界观" },
  { icon: "♙", label: "人物" },
  { icon: "⌘", label: "剧情" },
  { icon: "▤", label: "正文" },
];

const workspaceNavigation = [
  { icon: "⌂", label: "作品主页" },
  { icon: "◈", label: "世界观" },
  { icon: "♙", label: "人物" },
  { icon: "⌘", label: "剧情" },
  { icon: "⑂", label: "时间轴" },
  { icon: "▤", label: "正文" },
];

const workspaceModules = [
  {
    icon: "◈",
    label: "世界观",
    description: "管理世界设定、地理、历史与规则。",
  },
  {
    icon: "♙",
    label: "人物",
    description: "用自然语言添加人物设定，查看属性、来源与修订历史。",
  },
  {
    icon: "⌘",
    label: "剧情",
    description: "组织故事线、剧情阶段与关键事件。",
  },
  {
    icon: "⑂",
    label: "时间轴",
    description: "安排事件先后、并行分支与汇合。",
  },
  {
    icon: "▤",
    label: "正文",
    description: "管理小说卷章，撰写和编辑正文。",
  },
];

const pageDescriptions: Record<string, string> = {
  世界观: "管理故事发生的世界，包括地理、历史、制度、组织与规则。",
  人物: "建立人物档案，记录性格、心理、能力、状态与人物关系。",
  剧情: "组织故事线、剧情阶段、剧情单元与关键事件。",
  正文: "管理小说卷章，撰写和编辑正文内容。",
  设置: "管理工作空间与应用配置。",
};

function App() {
  const [home, setHome] = useState(true);
  const [scope, setScope] = useState(()=>Number(localStorage.getItem("novel.activeProject"))||0);
  useEffect(()=>{localStorage.setItem("novel.activeProject",String(scope))},[scope]);
  const [activePage, setActivePage] = useState("作品总览");
  const [activeProject, setActiveProject] = useState<Project | null>(null);

  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [trashProjects, setTrashProjects] = useState<Project[]>([]);
  const [trashLoading, setTrashLoading] = useState(false);
  const [trashError, setTrashError] = useState("");

  const [showCreateModal, setShowCreateModal] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [newProjectDescription, setNewProjectDescription] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");

  const [editingProject, setEditingProject] = useState<Project | null>(null);
  const [editingName, setEditingName] = useState("");
  const [editingDescription, setEditingDescription] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState("");

  // 统一管理确认弹窗与操作错误提示
  const [pendingAction, setPendingAction] = useState<{
    type: "trash" | "restore" | "permanent";
    project: Project;
  } | null>(null);
  const [operationError, setOperationError] = useState("");
  const [processingAction, setProcessingAction] = useState(false);

  // =========================
  // 加载正常作品
  // =========================

  async function loadProjects() {
    try {
      setLoading(true);
      setError("");

      const response = await apiFetch(`${API_BASE_URL}/api/projects`);

      if (!response.ok) {
        throw new Error(`服务器返回错误：${response.status}`);
      }

      const data: Project[] = await response.json();
      setProjects(data);
    } catch (err) {
      console.error("加载作品失败：", err);
      setError(
        err instanceof Error ? err.message : "无法连接后端服务器"
      );
    } finally {
      setLoading(false);
    }
  }

  // =========================
  // 加载回收站作品
  // =========================

  async function loadTrashProjects() {
    try {
      setTrashLoading(true);
      setTrashError("");

      const response = await apiFetch(
        `${API_BASE_URL}/api/trash/projects`
      );

      if (!response.ok) {
        throw new Error(`服务器返回错误：${response.status}`);
      }

      const data: Project[] = await response.json();
      setTrashProjects(data);
    } catch (err) {
      console.error("加载回收站失败：", err);
      setTrashError(
        err instanceof Error ? err.message : "无法加载回收站"
      );
    } finally {
      setTrashLoading(false);
    }
  }

  useEffect(() => {
    loadProjects();
  }, []);

  useEffect(() => {
    if (activePage === "回收站") {
      loadTrashProjects();
    }
  }, [activePage]);

  const isOverview = !activeProject && activePage === "作品总览";
  const isTrash = !activeProject && activePage === "回收站";

  // =========================
  // 打开作品与返回总览
  // =========================

  const [focusId,setFocusId]=useState<number>()
  function openRecent(row:Recent){
    const project=projects.find(p=>p.id===row.project_id)
    if(!project)return
    if(row.chapter)localStorage.setItem("novel.writer."+project.id,JSON.stringify({view:row.area,key:row.chapter}))
    setFocusId(row.entity_id)
    setActiveProject(project)
    setActivePage(row.section)
    window.scrollTo(0,0)
  }
  function openProject(project: Project) {
    setFocusId(undefined)
    setActiveProject(project);
    setActivePage("作品主页");
  }

  function returnToOverview() {
    setActiveProject(null);
    setActivePage("作品总览");
  }

  // =========================
  // 新建作品
  // =========================

  async function handleCreateProject() {
    if (!newProjectName.trim()) {
      setCreateError("请填写作品名称");
      return;
    }

    try {
      setCreating(true);
      setCreateError("");

      const response = await apiFetch(`${API_BASE_URL}/api/projects`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          name: newProjectName.trim(),
          description: newProjectDescription.trim(),
        }),
      });

      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.detail || `服务器返回错误：${response.status}`
        );
      }

      const createdProject: Project = await response.json();

      setProjects((current) => [createdProject, ...current]);

      setNewProjectName("");
      setNewProjectDescription("");
      setShowCreateModal(false);
    } catch (err) {
      setCreateError(
        err instanceof Error ? err.message : "创建作品失败"
      );
    } finally {
      setCreating(false);
    }
  }

  // =========================
  // 编辑作品
  // =========================

  function openEditModal(project: Project) {
    setEditingProject(project);
    setEditingName(project.name);
    setEditingDescription(project.description);
    setEditError("");
  }

  async function handleSaveEdit() {
    if (!editingProject) return;

    if (!editingName.trim()) {
      setEditError("作品名称不能为空");
      return;
    }

    try {
      setSavingEdit(true);
      setEditError("");

      const response = await apiFetch(
        `${API_BASE_URL}/api/projects/${editingProject.id}`,
        {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            name: editingName.trim(),
            description: editingDescription.trim(),
          }),
        }
      );

      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.detail || `服务器返回错误：${response.status}`
        );
      }

      const updatedProject: Project = await response.json();

      setProjects((current) =>
        current.map((project) =>
          project.id === updatedProject.id
            ? updatedProject
            : project
        )
      );

      setActiveProject((current) =>
        current?.id === updatedProject.id ? updatedProject : current
      );

      setEditingProject(null);
    } catch (err) {
      setEditError(
        err instanceof Error ? err.message : "保存修改失败"
      );
    } finally {
      setSavingEdit(false);
    }
  }

  // =========================
  // 移入回收站
  // =========================

  async function handleMoveToTrash(project: Project) {
    try {
      setProcessingAction(true);
      const response = await apiFetch(
        `${API_BASE_URL}/api/projects/${project.id}`,
        {
          method: "DELETE",
        }
      );

      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.detail || `服务器返回错误：${response.status}`
        );
      }

      setProjects((current) =>
        current.filter((item) => item.id !== project.id)
      );

      setEditingProject(null);

      setActiveProject((current) =>
        current?.id === project.id ? null : current
      );

      if (activeProject?.id === project.id) {
        setActivePage("作品总览");
      }

      if (activePage === "回收站") {
        await loadTrashProjects();
      }
    } catch (err) {
      setOperationError(
        err instanceof Error ? err.message : "移入回收站失败"
      );
    } finally {
      setProcessingAction(false);
      setPendingAction(null);
    }
  }

  // =========================
  // 恢复作品
  // =========================

  async function handleRestoreProject(project: Project) {
    try {
      setProcessingAction(true);
      const response = await apiFetch(
        `${API_BASE_URL}/api/trash/projects/${project.id}/restore`,
        {
          method: "POST",
        }
      );

      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.detail || `服务器返回错误：${response.status}`
        );
      }

      const result = await response.json();

      setTrashProjects((current) =>
        current.filter((item) => item.id !== project.id)
      );

      setProjects((current) => [
        result.project,
        ...current,
      ]);
    } catch (err) {
      setOperationError(
        err instanceof Error ? err.message : "恢复作品失败"
      );
    } finally {
      setProcessingAction(false);
      setPendingAction(null);
    }
  }

  // =========================
  // 永久删除
  // =========================

  async function handlePermanentDelete(project: Project) {
    try {
      setProcessingAction(true);
      const response = await apiFetch(
        `${API_BASE_URL}/api/trash/projects/${project.id}/permanent`,
        {
          method: "DELETE",
        }
      );

      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.detail || `服务器返回错误：${response.status}`
        );
      }

      setTrashProjects((current) =>
        current.filter((item) => item.id !== project.id)
      );
      forgetWorkspace(project.id);
    } catch (err) {
      setOperationError(
        err instanceof Error ? err.message : "永久删除失败"
      );
    } finally {
      setProcessingAction(false);
      setPendingAction(null);
    }
  }

  function confirmPendingAction() {
    if (!pendingAction || processingAction) return;

    const { type, project } = pendingAction;

    if (type === "trash") {
      void handleMoveToTrash(project);
    } else if (type === "restore") {
      void handleRestoreProject(project);
    } else {
      void handlePermanentDelete(project);
    }
  }

  // =========================
  // 日期格式化
  // =========================

  function formatDate(dateString: string) {
    const date = new Date(dateString);

    if (Number.isNaN(date.getTime())) {
      return "未知";
    }

    return date.toLocaleString("zh-CN");
  }

  // =========================
  // 页面
  // =========================

  function warehouse(id = 0) {
    const project = projects.find(p => p.id === id);
    if (project) openProject(project);
    else returnToOverview();
    setHome(false);
  }
  const selected = projects.find(p => p.id === scope);
  if (home) return <Studio key={selected?.id ?? 0} projects={projects} selected={selected}
    choose={setScope} warehouse={warehouse} created={project=>{setProjects(items=>[project,...items]);setScope(project.id)}} />;
  return (
    <div className="app-shell">
      <Rail home={false} onHome={() => {setScope(activeProject?.id ?? scope); setHome(true)}} onWarehouse={returnToOverview} />
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-icon">N</div>
          <span>NovelStudio</span>
        </div>

        <div className="nav-section">
          <div className="nav-heading">工作空间</div>

          {(activeProject ? workspaceNavigation : navigation).map((item) => (
            <button
              key={item.label}
              className={`nav-item ${
                activePage === item.label ? "active" : ""
              }`}
              title={item.label} aria-label={item.label} onClick={() => {setFocusId(undefined);setActivePage(item.label)}}
            >
              <span className="nav-icon">{item.icon}</span>
              {item.label}
            </button>
          ))}
        </div>

        <div className="sidebar-bottom">
          {activeProject ? (
            <button className="nav-item" aria-label="返回作品总览" onClick={returnToOverview}>
              <span className="nav-icon">←</span>
              返回作品总览
            </button>
          ) : (
            <>
              <button
                className={`nav-item ${
                  activePage === "回收站" ? "active" : ""
                }`}
                aria-label="回收站" onClick={() => setActivePage("回收站")}
              >
                <span className="nav-icon">♲</span>
                回收站
              </button>

              <button
                className={`nav-item ${
                  activePage === "设置" ? "active" : ""
                }`}
                aria-label="设置" onClick={() => setActivePage("设置")}
              >
                <span className="nav-icon">⚙</span>
                设置
              </button>
            </>
          )}

          <div className="user-profile">
            <div className="avatar">N</div>
            <div>
              <strong>创作者</strong>
              <span>本地工作空间</span>
            </div>
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb">
            {activeProject ? (
              <>
                <button
                  className="breadcrumb-link"
                  onClick={returnToOverview}
                >
                  我的作品
                </button>
                <span>/</span> {activeProject.name} <span>/</span> {activePage}
              </>
            ) : (
              <>我的作品 <span>/</span> {activePage}</>
            )}
          </div>

          <div className="topbar-actions">
            <button className="icon-button">⌕</button>
            <button className="ai-button" onClick={() => {setScope(activeProject?.id ?? 0); setHome(true)}}>✦ AI 助手</button>
          </div>
        </header>

        {/* =========================
            作品总览
            ========================= */}

        {isOverview && (
          <div className="dashboard">
            <section className="welcome-section">
              <div>
                <div className="eyebrow">PROJECT OVERVIEW</div>
                <h1>创作，从这里开始。</h1>
                <p>
                  管理你的故事、人物与世界，让每一个想法都有迹可循。
                </p>
              </div>

              <button
                className="primary-button"
                onClick={() => {
                  setCreateError("");
                  setShowCreateModal(true);
                }}
              >
                ＋ 新建作品
              </button>
            </section>

            <section>
              <div className="panel-heading">
                <h3>我的作品</h3>
                <span className="muted">
                  {projects.length} 部作品
                </span>
              </div>

              {loading ? (
                <div className="panel empty-page">
                  <p>正在读取作品数据……</p>
                </div>
              ) : error ? (
                <div className="panel empty-page">
                  <h2>作品数据加载失败</h2>
                  <p>{error}</p>
                  <p>请确认后端服务器正在运行。</p>
                </div>
              ) : projects.length === 0 ? (
                <div className="panel empty-page">
                  <div className="empty-icon">✦</div>
                  <h2>还没有作品</h2>
                  <p>你的作品将在创建后显示在这里。</p>
                </div>
              ) : (
                <div className="project-list">
                  {projects.map((project) => (
                    <section
                      className="project-card"
                      key={project.id}
                    >
                      <div className="project-cover">N</div>

                      <div className="project-info">
                        <div className="project-label">作品</div>
                        <h2>{project.name}</h2>
                        <p>
                          {project.description || "暂无作品简介"}
                        </p>
                        <span className="project-status">
                          {project.status}
                        </span>
                      </div>

                      <div className="project-meta">
                        <span>最近更新</span>
                        <strong>
                          {formatDate(project.updated_at)}
                        </strong>

                        <button
                          className="open-project-button"
                          onClick={() => openProject(project)}
                        >
                          打开作品
                        </button>

                        <button
                          className="edit-project-button"
                          onClick={() => openEditModal(project)}
                        >
                          编辑作品
                        </button>
                      </div>
                    </section>
                  ))}
                </div>
              )}
            </section>

            <LibraryIndex projects={projects} open={openRecent}/>
          </div>
        )}

        {/* =========================
            回收站
            ========================= */}

        {isTrash && (
          <div className="dashboard">
            <section className="welcome-section">
              <div>
                <div className="eyebrow">RECYCLE BIN</div>
                <h1>回收站</h1>
                <p>
                  移入回收站的作品会暂时保留，可以恢复，也可以永久删除。
                </p>
              </div>

              <button
                className="secondary-button"
                onClick={loadTrashProjects}
                disabled={trashLoading}
              >
                {trashLoading ? "正在刷新……" : "刷新列表"}
              </button>
            </section>

            <section>
              <div className="panel-heading">
                <h3>已删除的作品</h3>
                <span className="muted">
                  {trashProjects.length} 部作品
                </span>
              </div>

              {trashLoading ? (
                <div className="panel empty-page">
                  <p>正在读取回收站……</p>
                </div>
              ) : trashError ? (
                <div className="panel empty-page">
                  <h2>回收站加载失败</h2>
                  <p>{trashError}</p>
                  <p>请确认后端服务器正在运行。</p>
                </div>
              ) : trashProjects.length === 0 ? (
                <div className="panel empty-page">
                  <div className="empty-icon">♲</div>
                  <h2>回收站是空的</h2>
                  <p>移入回收站的作品会显示在这里。</p>
                </div>
              ) : (
                <div className="project-list">
                  {trashProjects.map((project) => (
                    <section
                      className="project-card"
                      key={project.id}
                    >
                      <div className="project-cover">N</div>

                      <div className="project-info">
                        <div className="project-label">
                          已移入回收站
                        </div>
                        <h2>{project.name}</h2>
                        <p>
                          {project.description || "暂无作品简介"}
                        </p>
                        <span className="project-status">
                          {project.status}
                        </span>
                      </div>

                      <div className="project-meta">
                        <span>删除时间</span>
                        <strong>
                          {project.deleted_at
                            ? formatDate(project.deleted_at)
                            : "未知"}
                        </strong>

                        <button
                          className="edit-project-button"
                          style={{
                            marginTop: "12px",
                          }}
                          onClick={() =>
                            setPendingAction({ type: "restore", project })
                          }
                        >
                          恢复作品
                        </button>

                        <button
                          className="edit-project-button"
                          style={{
                            marginTop: "8px",
                            color: "#a05b52",
                            borderColor: "#d9b8b3",
                          }}
                          onClick={() =>
                            setPendingAction({ type: "permanent", project })
                          }
                        >
                          永久删除
                        </button>
                      </div>
                    </section>
                  ))}
                </div>
              )}
            </section>
          </div>
        )}

        {/* =========================
            作品内部工作区
            ========================= */}

        {!isOverview && !isTrash && (
          <div className={activeProject&&activePage==="正文"?"dashboard writingDashboard":"dashboard"}>
            {activeProject && activePage === "作品主页" ? (
              <>
                <section className="welcome-section">
                  <div>
                    <div className="eyebrow">PROJECT WORKSPACE</div>
                    <h1>{activeProject.name}</h1>
                    <p>
                      {activeProject.description || "这部作品还没有添加简介。"}
                    </p>
                  </div>

                  <button
                    className="secondary-button"
                    onClick={() => openEditModal(activeProject)}
                  >
                    编辑作品信息
                  </button>
                </section>

                <section className="workspace-module-grid">
                  {workspaceModules.map((module) => (
                    <button
                      className="workspace-module-card"
                      key={module.label}
                      onClick={() => {setFocusId(undefined);setActivePage(module.label)}}
                    >
                      <span className="workspace-module-icon">
                        {module.icon}
                      </span>
                      <strong>{module.label}</strong>
                      <span>{module.description}</span>
                      <span className="workspace-module-enter">
                        进入模块 →
                      </span>
                    </button>
                  ))}
                </section>
              </>
            ) : activeProject && activePage==="时间轴" ? (
              <Timeline key={activeProject.id} id={activeProject.id} title={activeProject.name} back={()=>setActivePage("作品主页")}/>
            ) : activeProject && activePage==="正文" ? (
              <ProjectWriting key={activeProject.id} project={activeProject} back={()=>setActivePage("作品主页")}/>
            ) : activeProject && workspaceModules.some(module => module.label === activePage) ? (
              <SettingWorkspace
                key={activeProject.id + activePage}
                focusId={focusId}
                section={activePage}
                onBack={() => setActivePage("作品主页")}
                projectId={activeProject.id}
                base={API_BASE_URL + "/api/projects/" + activeProject.id}
              />
            ) : (
              <>
                <section className="welcome-section">
                  <div>
                    <div className="eyebrow">
                      {activeProject ? activeProject.name : "NOVEL WORKSPACE"}
                    </div>
                    <h1>{activePage}</h1>
                    <p>{pageDescriptions[activePage]}</p>
                  </div>

                  {activeProject && (
                    <button
                      className="secondary-button"
                      onClick={() => setActivePage("作品主页")}
                    >
                      返回作品主页
                    </button>
                  )}
                </section>

                {activePage==="设置"?<WarehouseSettings done={returnToOverview}/>:
                  <LibraryIndex key={activePage} section={activePage} projects={projects} open={openRecent} enter={id=>{
                    setFocusId(undefined);setActiveProject(projects.find(p=>p.id===id)??null);window.scrollTo(0,0)
                  }}/>}
              </>
            )}
          </div>
        )}

        {/* =========================
            新建作品弹窗
            ========================= */}

        {showCreateModal && (
          <div
            className="modal-overlay"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget && !creating) {
                setShowCreateModal(false);
              }
            }}
          >
            <div
              className="create-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="create-modal-title"
            >
              <div className="modal-header">
                <h2 id="create-modal-title">新建作品</h2>
                <button
                  className="modal-close"
                  onClick={() => setShowCreateModal(false)}
                >
                  ×
                </button>
              </div>

              <div className="modal-body">
                <label>作品名称</label>
                <input
                  type="text"
                  placeholder="给你的故事起个名字"
                  value={newProjectName}
                  onChange={(event) =>
                    setNewProjectName(event.target.value)
                  }
                  maxLength={100}
                />

                <label>作品简介</label>
                <textarea
                  placeholder="简单介绍一下这部作品（选填）"
                  value={newProjectDescription}
                  onChange={(event) =>
                    setNewProjectDescription(event.target.value)
                  }
                  maxLength={2000}
                  rows={4}
                />

                {createError && (
                  <p className="modal-error">{createError}</p>
                )}
              </div>

              <div className="modal-footer">
                <button
                  className="secondary-button"
                  onClick={() => setShowCreateModal(false)}
                  disabled={creating}
                >
                  取消
                </button>

                <button
                  className="primary-button"
                  onClick={handleCreateProject}
                  disabled={creating}
                >
                  {creating ? "正在创建……" : "创建作品"}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* =========================
            编辑作品弹窗
            ========================= */}

        {editingProject && (
          <div
            className="modal-overlay"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget && !savingEdit) {
                setEditingProject(null);
              }
            }}
          >
            <div
              className="create-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="edit-modal-title"
            >
              <div className="modal-header">
                <h2 id="edit-modal-title">编辑作品</h2>
                <button
                  className="modal-close"
                  onClick={() => setEditingProject(null)}
                  disabled={savingEdit}
                >
                  ×
                </button>
              </div>

              <div className="modal-body">
                <label>作品名称</label>
                <input
                  type="text"
                  value={editingName}
                  onChange={(event) =>
                    setEditingName(event.target.value)
                  }
                  maxLength={100}
                />

                <label>作品简介</label>
                <textarea
                  value={editingDescription}
                  onChange={(event) =>
                    setEditingDescription(event.target.value)
                  }
                  maxLength={2000}
                  rows={4}
                />

                {editError && (
                  <p className="modal-error">{editError}</p>
                )}
              </div>

              <div className="modal-footer edit-modal-footer">
                <button
                  className="edit-project-trash-button"
                  onClick={() => {
                    if (editingProject) {
                      setPendingAction({
                        type: "trash",
                        project: editingProject,
                      });
                    }
                  }}
                  disabled={savingEdit || !editingProject}
                >
                  移入回收站
                </button>

                <div className="edit-modal-actions">
                  <button
                    className="secondary-button"
                    onClick={() => setEditingProject(null)}
                    disabled={savingEdit}
                  >
                    取消
                  </button>

                  <button
                    className="primary-button"
                    onClick={handleSaveEdit}
                    disabled={savingEdit}
                  >
                    {savingEdit ? "正在保存……" : "保存修改"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 统一操作确认弹窗 */}
        {pendingAction && (
          <div
            className="modal-overlay"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget && !processingAction) {
                setPendingAction(null);
              }
            }}
          >
            <div
              className={`confirm-modal ${
                pendingAction.type === "permanent" ? "danger" : ""
              }`}
              role="dialog"
              aria-modal="true"
              aria-labelledby="confirm-modal-title"
            >
              <div className="confirm-modal-icon">
                {pendingAction.type === "permanent"
                  ? "!"
                  : pendingAction.type === "restore"
                    ? "↶"
                    : "♲"}
              </div>

              <div className="confirm-modal-content">
                <div className="confirm-modal-eyebrow">
                  {pendingAction.type === "permanent"
                    ? "PERMANENT ACTION"
                    : "PLEASE CONFIRM"}
                </div>

                <h2 id="confirm-modal-title">
                  {pendingAction.type === "trash"
                    ? "移入回收站"
                    : pendingAction.type === "restore"
                      ? "恢复作品"
                      : "永久删除作品"}
                </h2>

                <p>
                  确定要
                  {pendingAction.type === "trash"
                    ? "将"
                    : pendingAction.type === "restore"
                      ? "恢复"
                      : "永久删除"}
                  <strong>《{pendingAction.project.name}》</strong>
                  {pendingAction.type === "trash"
                    ? "吗？作品数据会暂时保留，你之后可以恢复。"
                    : pendingAction.type === "restore"
                      ? "吗？恢复后，它会重新出现在作品总览中。"
                      : "吗？作品数据将从数据库中删除，此操作无法撤销。"}
                </p>
              </div>

              <div className="modal-footer">
                <button
                  className="secondary-button"
                  onClick={() => setPendingAction(null)}
                  disabled={processingAction}
                >
                  取消
                </button>

                <button
                  className={
                    pendingAction.type === "permanent"
                      ? "danger-button"
                      : "primary-button"
                  }
                  onClick={confirmPendingAction}
                  disabled={processingAction}
                >
                  {processingAction
                    ? "正在处理……"
                    : pendingAction.type === "trash"
                      ? "移入回收站"
                      : pendingAction.type === "restore"
                        ? "确认恢复"
                        : "永久删除"}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* 统一错误提示弹窗 */}
        {operationError && (
          <div
            className="modal-overlay"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget) {
                setOperationError("");
              }
            }}
          >
            <div
              className="confirm-modal"
              role="alertdialog"
              aria-modal="true"
              aria-labelledby="operation-error-title"
            >
              <div className="confirm-modal-icon error-icon">!</div>

              <div className="confirm-modal-content">
                <div className="confirm-modal-eyebrow">OPERATION FAILED</div>
                <h2 id="operation-error-title">操作未能完成</h2>
                <p>{operationError}</p>
              </div>

              <div className="modal-footer">
                <button
                  className="primary-button"
                  onClick={() => setOperationError("")}
                >
                  知道了
                </button>
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

export default App;

