import React, {useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import {Sun, Moon, Activity, ChartColumn, Wallet, ClipboardCheck, Cable, Menu} from "lucide-react";
import {Explorer} from "./Explorer.jsx";
import {Turn} from "./Turn.jsx";
import {Evaluations, EvalDialog} from "./Evaluations.jsx";
import {Analytics} from "./Analytics.jsx";
import {Reports, Prices} from "./Reports.jsx";
import {link, pageSize, useData, useRoute, Notice} from "./shared.jsx";
import "@fontsource-variable/ibm-plex-sans";
import "./style.css";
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
    <a className="brand" href={link("turns")}>
      <span aria-hidden="true" className="brand-mark">
        <i />
        <i />
        <i />
        <i />
      </span>
      RunFlag
    </a>
  );
}


const navs = [
  ["turns","실행 탐색",Activity],["analytics","사용 분석",ChartColumn],
  ["reports","비용 분석",Wallet],["evaluations","평가 기록",ClipboardCheck],
  ["connect","수집기 연결",Cable]
];
const access = {role:"admin",workspace:{name:"RunFlag"}};
function App(){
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
      <div className="page-heading"><h1>{view==="turn"?"턴 상세":view==="prices"?"모델 단가":navs.find(([k])=>k===section)?.[1]}</h1>
      <button className="btn" onClick={refresh}>새로고침</button></div>
      {error&&<Notice error={error}/>}
      {group&&<Explorer view={view} filters={filters} data={data} openEval={select} revision={revision} state="connected"/>}
      {view==="turn"&&<Turn data={data} revision={revision} openEval={select}/>}
      {view==="analytics"&&<Analytics data={data} filters={filters}/>}
      {view==="evaluations"&&<Evaluations data={data} filters={filters}/>}
      {view==="reports"&&<Reports access={access} revision={revision}/>}
      {view==="prices"&&<Prices access={access} revision={revision} updated={refresh}/>}
      {view==="connect"&&<section className="board detail-board">
        <h2>로컬 에이전트 연결</h2>
        <p>SDK의 <code>RUNFLAG_ENDPOINT</code>를 <code>{endpoint}</code>로 지정하고 서버와 같은 <code>RUNFLAG_API_KEY</code>를 설정하세요.</p>
        <p>OpenTelemetry 내보내기 주소는 <code>{endpoint}/v1/traces</code>입니다. Authorization 헤더에 Bearer 방식으로 수집 키를 전달하세요.</p>
        <p>실행 탐색 화면은 5초마다 갱신됩니다.</p>
      </section>}
    </main>
    {target&&<EvalDialog target={target} close={()=>select(null)} saved={()=>{select(null);refresh()}}/>}
  </div>
}
createRoot(document.getElementById("root")).render(<App/>);
