import React, { useEffect, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { date, duration, Empty, link, Notice, number, Pager, pageSize, post, Status, useData } from "./shared.jsx";
import "./batches.css";

function Progress({job}) {
  const size = job.size_conflict ? null : job.expected;
  return <div className="batch-progress">
    <b>종료 {number(job.finished)} / {size ? number(size) : "미정"}</b>
    {size && <progress value={job.finished} max={size} aria-label="종료한 작업 수" />}
    <small>{job.size_conflict ? "예정 건수 불일치" : size ? "미수신 " + number(job.missing) : "수신 " + number(job.received)}</small>
  </div>;
}

function Summary({job}) {
  return <div className="batch-summary">
    <div>
      <h2>{job.batch_id}</h2>
      <p>{job.harness} · 수집원 {number(job.sources)}곳 · {job.source_verified ? "인증" : "인증 미확인"}</p>
      <div className="batch-counts">
        <span>성공 {number(job.succeeded)}</span><span>오류 {number(job.failed)}</span>
        <span>실행 중 {number(job.running)}</span><span>수신 지연 {number(job.stale)}</span>
        <span>재시도한 작업 {number(job.retried)}</span>
      </div>
    </div>
    <Progress job={job}/>
    <div>
      <strong>추정 모델 비용 {job.cost_usd == null ? "미확인" :
        job.cost_usd.toLocaleString("en-US",{style:"currency",currency:"USD",maximumFractionDigits:8})}</strong>
      <p>{number(job.tokens)} 토큰 · 시도 {number(job.total_attempts)}건 중 {number(job.priced)}건 계산</p>
    </div>
    <small>작업 상태는 마지막 시도를 기준으로 합니다. 비용에는 이전 시도와 연결된 서브에이전트가 포함됩니다.
      {job.anonymous > 0 && " 작업 ID가 없는 " + number(job.anonymous) + "건은 트레이스별로 셉니다."}
    </small>
  </div>;
}

function Jobs({rows}) {
  return <table className="records">
    <thead><tr>{["배치 / 실행 환경","진행 상황","성공","오류","실행 중","수신 지연","재시도 작업","마지막 시작"].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{rows.map(job=>{
      const url = link("batches",{batch_id:job.batch_id,harness:job.harness,source_verified:job.source_verified});
      return <tr key={url}>
        <td><a className="row-title" href={url}>{job.batch_id}</a>
          <small>{job.harness} · {job.source_verified ? "인증" : "인증 미확인"}</small></td>
        <td><Progress job={job}/></td>
        <td>{number(job.succeeded)}</td>
        <td>{job.failed ? <a className="link" href={url+"&show=error"}>{number(job.failed)}건 보기</a> : "0"}</td>
        <td>{number(job.running)}</td><td>{number(job.stale)}</td>
        <td>{number(job.retried)}</td><td>{date(job.last_start)}</td>
      </tr>;
    })}</tbody>
  </table>;
}

function Items({rows}) {
  return <table className="records">
    <thead><tr>{["작업 / 트레이스","상태","시도 번호","사용자 / 수집원","소요 시간","턴 토큰","시작 시각"].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{rows.map(row=><tr key={row.trace_id}>
      <td><a className="row-title" href={link("turn/"+row.trace_id)}>{row.item_id ?? row.trace_id}</a>
        <small className="mono">{row.trace_id.slice(0,12)}…</small></td>
      <td><Status value={row.status}/></td><td>{row.attempt} · {row.rn===1?"최근":"이전"}</td>
      <td>{row.user_id}<small>{row.source}</small></td>
      <td>{["running","stale"].includes(row.status) ? "—" : duration(row.duration_ms)}</td>
      <td>{number(row.total_tokens)}</td><td>{date(row.start_time)}</td>
    </tr>)}</tbody>
  </table>;
}

const providerStates = {
  submitted: ["제출됨", "pending"], in_progress: ["처리 중", "running"], finalizing: ["결과 정리 중", "running"],
  cancelling: ["취소 중", "pending"], completed: ["완료", "ok"], expired: ["기한 만료", "error"],
  failed: ["실패", "error"], cancelled: ["취소됨", "stale"], not_found: ["찾을 수 없음", "error"], unknown: ["확인 중", "pending"],
};

export default function Batches({data,filters}) {
  const detail = !!filters.batch_id;
  const rows = data?.rows?.slice(0,pageSize);
  const update = (form) => {
    location.hash = link("batches",{...filters,...Object.fromEntries(new FormData(form)),offset:0});
  };
  return <section className="board batch-view">
    <div className="section-head">
      <h2>{detail ? "배치 상세" : "배치 실행"}</h2>
      {detail ? <a className="btn" href={link("batches")}>배치 목록</a> :
        <a className="link" href={link("connect")}>SDK 연결 방법</a>}
    </div>
    {data?.summary && <Summary job={data.summary}/>}

    <form className="filter-bar" key={JSON.stringify(filters)}
      onSubmit={e=>{e.preventDefault();update(e.currentTarget);}}>
      <div className="search">
        <Search size={16}/>
        <input name="q" aria-label="배치 검색" maxLength={128} defaultValue={filters.q || ""}
          placeholder={detail ? "작업, 세션, 사용자, 트레이스 ID" : "배치 ID 또는 실행 환경"}/>
        <button className="btn" type="submit">검색</button>
      </div>
      {detail && <select aria-label="작업 상태" name="show" defaultValue={filters.show||"latest"}
        onChange={e=>update(e.target.form)}>
        <option value="latest">작업별 마지막 시도</option>
        <option value="error">마지막 시도 오류</option>
        <option value="pending">실행 중 · 수신 지연</option>
        <option value="retried">재시도한 작업의 모든 시도</option>
        <option value="history">모든 시도</option>
      </select>}
      {filters.q && <a className="link" href={link("batches",{...filters,q:null,offset:0})}>검색 해제</a>}
    </form>
    {!rows ? <p className="loading">배치를 불러오는 중…</p> : rows.length ?
      <div className="table-scroll">{detail ? <Items rows={rows}/> : <Jobs rows={rows}/>}</div> :
      detail || filters.q ? <Empty title="조건에 맞는 기록이 없습니다" text="검색어 또는 표시 범위를 확인하세요."/> :
        <Empty title="수신한 배치가 없습니다" text="배치마다 고유 ID를 지정하세요. SDK에 작업별 ID를 전달하면 재시도까지 묶어서 볼 수 있습니다."
               action="SDK 연결 방법" href={link("connect")}/>}
    {rows && <Pager path="batches" filters={filters} count={data.rows.length}/>}
  </section>;
}
