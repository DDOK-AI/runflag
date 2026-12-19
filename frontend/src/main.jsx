import React, {useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import {Sun, Moon, Activity, ChartColumn, Wallet, ClipboardCheck, Cable, Menu} from "lucide-react";
import {Explorer} from "./Explorer.jsx";
import {Turn} from "./Turn.jsx";
import {Evaluations, EvalDialog} from "./Evaluations.jsx";
import {Analytics} from "./Analytics.jsx";
import {Reports, Prices} from "./Reports.jsx";
import {scopeRequests, post, CopyText, link, pageSize, useData, useRoute, Notice} from "./shared.jsx";
import "@fontsource-variable/ibm-plex-sans";
import "./style.css";
import "./organization.css";
function apiFor(view, id, filters) {
  if (view === "analytics")
    return "/api/analytics?days=" + encodeURIComponent(filters.days ?? "7");
  if (view === "turn") return "/api/turns/" + encodeURIComponent(id);
  if (!["turns", "sessions", "users", "batches", "evaluations", "hub"].includes(view))
    return "";
  const params = new URLSearchParams(filters);
  params.set("limit", String(pageSize + 1));
  return "/api/" + view + "?" + params;
}

function ThemeSwitch() {
  const [theme, setTheme] = useState(
    () => localStorage.getItem("runflag-theme") || "dark",
  );
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("runflag-theme", theme);
  }, [theme]);
  const label = theme === "dark" ? "라이트 테마" : "다크 테마";
  return (
    <button
      className="iconlink"
      aria-label={label}
      title={label}
      onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
    >
      {theme === "dark" ? <Sun /> : <Moon />}
    </button>
  );
}

function Logo() {
  return (
    <a className="brand" href={link("projects")}>
      <img src="/static/runflag.svg" width="36" height="36" alt="" />
      RunFlag
    </a>
  );
}


const navs = [
  ["turns","실행 탐색",Activity],["analytics","사용 분석",ChartColumn],
  ["reports","비용 분석",Wallet],["evaluations","평가 기록",ClipboardCheck],
  ["connect","프로젝트 설정",Cable]
];
const access = {role:"admin",workspace:{name:"RunFlag"}};
const projectId = location.pathname.split("/")[2] || "local";
scopeRequests(projectId);
function App(){
  const route=useRoute();
  const {data,error}=useData("/api/projects",0);
  if(!data) return <main className="frame"><Notice error={error}/></main>;
  if(!location.hash || location.hash==="#/" || route.view==="projects") return <Directory rows={data}/>;
  const project=data.find(p=>p.id===projectId);
  return project ? <Dashboard project={project}/> : <a href="/#/projects">프로젝트 목록</a>;
}

function Directory({rows}){
  const [query,search]=useState("");
  const [error,fail]=useState("");
  const [pending,busy]=useState(false);
  async function create(e){
    e.preventDefault();
    busy(true);
    try {
      const p=await post("/api/projects",{action:"create",name:e.currentTarget.elements.label.value});
      location.assign("/p/"+p.id+"/#/turns");
    } catch(err){ fail(err.message);busy(false); }
  }
  return <div className="shell">
    <header className="mast"><div className="frame top"><Logo/><ThemeSwitch/></div></header>
    <main className="frame">
      <div className="page-heading"><h1>프로젝트</h1></div>
      <Notice error={error}/>
      <div className="stack directory">
        <section className="panel">
          <div className="section-head"><h2>내 프로젝트 · {rows.length}</h2>
            <input type="search" value={query} onChange={e=>search(e.target.value)} aria-label="프로젝트 검색" placeholder="프로젝트 검색"/>
          </div>
          {rows.filter(p=>p.name.toLowerCase().includes(query.trim().toLowerCase())).map(p=>
            <a key={p.id} className="project-row" href={"/p/"+p.id+"/#/turns"}>
              <strong>{p.name}</strong><span>{p.id==="local"?"기본":p.active?"키 발급됨":"키 미발급"}</span><code>{p.id.slice(0,8)}</code>→
            </a>)}
        </section>
        <section className="panel">
          <div className="section-head"><h2>프로젝트 만들기</h2></div>
          <form onSubmit={create} className="org-body">
            <p>실행 기록과 쓰기 키가 분리됩니다. 대시보드에 접근할 수 있는 모든 사용자가 모든 프로젝트를 관리할 수 있습니다.</p>
            <input name="label" required maxLength={80} placeholder="새 프로젝트 이름" aria-label="새 프로젝트 이름"/>
            <button className="btn primary" disabled={pending}>만들고 열기</button>
          </form>
        </section>
      </div>
    </main>
  </div>;
}

function Keys({project}){
  const {data}=useData("/api/projects",0);
  const [issued,setActive]=useState(null);
  const active=issued ?? data?.find(p=>p.id===project.id)?.active ?? project.active;
  const [key,reveal]=useState("");
  const [error,fail]=useState("");
  const [pending,busy]=useState(false);
  async function update(){
    if(active && !confirm("키를 폐기하면 이 키로 실행을 전송할 수 없습니다. 계속할까요?")) return;
    busy(true);fail("");
    try {
      const result=await post("/api/projects",{action:active?"revoke":"issue",id:project.id});
      reveal(result.value || "");setActive(!!result.value);
    } catch(err){fail(err.message)} finally {busy(false)}
  }
  return <section className="panel org-body">
    <h2>프로젝트 쓰기 키</h2>
    <Notice error={error}/>
    {project.id==="local"?<p>기본 프로젝트는 서버를 시작할 때 설정한 RUNFLAG_API_KEY를 사용합니다.</p>:
      key?<><strong>지금 한 번만 표시됩니다. 안전하게 저장하세요.</strong><CopyText value={key}/>
      <button className="btn" onClick={()=>reveal("")}>저장 완료 · 키 숨기기</button></>:
      <button className="btn" disabled={pending} onClick={update}>{active?"쓰기 키 폐기":"쓰기 키 발급"}</button>}
    <p>프로젝트를 열어도 수집 대상은 바뀌지 않습니다. 전송할 서비스의 RUNFLAG_API_KEY를 변경하고 재시작하세요.</p>
  </section>;
}
function Dashboard({project}){
  const {view,id,filters}=useRoute();
  const [revision,bump]=useState(0);
  const [menu,setMenu]=useState(false);
  const [target,select]=useState(null);
  const refresh=()=>bump(n=>n+1);
  useEffect(()=>{const t=setInterval(()=>{if(!document.hidden)refresh()},5000);return ()=>clearInterval(t)},[]);
  const {data,error}=useData(apiFor(view,id,filters),revision);
  const group=["turns","sessions","batches","users"].includes(view);
  const section=group||view==="turn"?"turns":view==="prices"?"reports":view;
  const endpoint=location.origin;
  return <div className="shell">
    <header className="mast"><div className="frame top">
      <Logo/>
      <nav className={"nav"+(menu?" open":"")} aria-label="주 탐색">
        {navs.map(([k,label,Icon])=><a key={k} href={link(k)} onClick={()=>setMenu(false)} aria-current={section===k?"page":undefined}><Icon size={16}/>{label}</a>)}
      </nav>
      <div className="top-tools"><ThemeSwitch/><button className="iconlink" aria-label="탐색" onClick={()=>setMenu(!menu)}><Menu/></button></div>
    </div></header>
    <main className="frame" id="workspace">
      <nav className="project-crumb"><a className="link" href="/#/projects">모든 프로젝트</a> / <strong>{project.name}</strong></nav>
      <div className="page-heading"><h1>{view==="turn"?"턴 상세":view==="prices"?"모델 단가":navs.find(([k])=>k===section)?.[1]}</h1>
      <button className="btn" onClick={refresh}>새로고침</button></div>
      {error&&<Notice error={error}/>}
      {group&&<Explorer view={view} filters={filters} data={data} openEval={select} revision={revision} state="connected"/>}
      {view==="turn"&&<Turn data={data} revision={revision} openEval={select}/>}
      {view==="analytics"&&<Analytics data={data} filters={filters}/>}
      {view==="evaluations"&&<Evaluations data={data} filters={filters}/>}
      {view==="reports"&&<Reports access={access} revision={revision}/>}
      {view==="prices"&&<Prices access={access} revision={revision} updated={refresh}/>}
      {view==="connect"&&<Keys project={project}/>}
      {view==="connect"&&<section className="board detail-board">
        <h2>수집기 연결</h2>
        <p>SDK의 <code>RUNFLAG_ENDPOINT</code>를 <code>{endpoint}</code>로 지정하고 이 프로젝트의 <code>RUNFLAG_API_KEY</code>를 설정하세요.</p>
        <p>OpenTelemetry 내보내기 주소는 <code>{endpoint}/v1/traces</code>입니다. Authorization 헤더에 Bearer 방식으로 수집 키를 전달하세요.</p>
        <h2>코딩 에이전트 연결</h2>
        <p>Codex와 Claude Code는 <a className="link" href="https://github.com/DDOK-AI/runflag/blob/main/AGENTS.md">훅 설치 안내</a>에 따라 연결하세요. 키는 로컬 환경 변수에만 저장하세요.</p>
        <p>실행 탐색 화면은 5초마다 갱신됩니다.</p>
      </section>}
    </main>
    {target&&<EvalDialog target={target} close={()=>select(null)} saved={()=>{select(null);refresh()}}/>}
  </div>
}
createRoot(document.getElementById("root")).render(<App/>);
