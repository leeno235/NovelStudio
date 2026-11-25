
import { useEffect, useState } from "react";

function App() {
  const [status, setStatus] = useState("正在连接后端...");

  useEffect(() => {
    fetch("http://127.0.0.1:8000/api/health")
      .then((response) => {
        if (!response.ok) {
          throw new Error("后端响应异常");
        }
        return response.json();
      })
      .then((data) => {
        setStatus(
          `连接成功：${data.app} v${data.version}`
        );
      })
      .catch(() => {
        setStatus("连接失败，请检查后端是否启动");
      });
  }, []);

  return (
    <main
      style={{
        maxWidth: "900px",
        margin: "80px auto",
        padding: "24px",
        fontFamily: "sans-serif",
      }}
    >
      <h1>NovelStudio</h1>
      <p>AI 长篇小说创作工作站</p>

      <hr />

      <h2>开发环境检测</h2>
      <p>{status}</p>
      <p>项目正在初始化。</p>
    </main>
  );
}

export default App;
