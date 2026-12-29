(() => {
  "use strict";
  const root = document.getElementById("app");
  const demo = null;
  const key = "ems-qbank-beta-session-v1";
  const adminKey = "ems-qbank-beta-admin-v1";
  const escape = (v) => String(v ?? "").replace(/[&<>"']/g, ch =>
    ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[ch]));
  const date = t => new Date(t).toLocaleString("en-US",{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
  const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const pct = (n,d) => d ? `${Math.round(100*n/d)}%` : "—";
  const uid = () => crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const statuses = {open:"In practice",under_review:"In review",restored:"Restored",retired:"Retired",superseded:"Revised",paused:"Paused",rejected:"Rejected"};
  const paths = {
    next:'M4 12h16m-6-6 6 6-6 6', back:'M20 12H4m6-6-6 6 6 6', check:'m4 12 5 5L20 6',
    flag:'M5 21V4m0 1c5-5 9 4 15-1v10c-6 5-10-4-15 1', people:'M14 20v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2m10-14a4 4 0 1 1-8 0 4 4 0 0 1 8 0m4-3a4 4 0 0 1 0 7m1 4c3 0 5 2 5 5v1',
    book:'M12 6c-3-2-7-2-10-1v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1v14',
    close:'M6 6l12 12M18 6 6 18', chart:'M5 20v-6m7 6V4m7 16V9',
    pause:'M8 5v14M16 5v14', download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
    reset:'M3 4v6h6M4 9a9 9 0 1 1 1 9', clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l4 2',
  };
  const icon = k => `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[k]}"/></svg>`;
  const btn = (action,label,cls="",extra="") => `<button type="button" class="${cls}" data-go="${action}" ${extra}>${label}</button>`;
  const tag = s => `<span class="status ${escape(s)}">${escape(statuses[s] || s)}</span>`;
  const titleCase = s => s && s.toUpperCase() === s ? s.toLowerCase().replace(/\b\w/g,x=>x.toUpperCase()).replace(/\bEms\b/g,"EMS").replace(/\b(And|Of|The)\b/g,x=>x.toLowerCase()) : s;
  const option = (v,t,selected) => `<option value="${escape(v)}" ${v===selected?"selected":""}>${escape(t)}</option>`;
  const shuffle = a => {
    const b = a.slice();
    for(let i=b.length-1;i>0;i--) {
      const j = Math.floor(Math.random()*(i+1));
      [b[i],b[j]] = [b[j],b[i]];
    }
    return b;
  };
  const defaults = () => ({domain:"", topic_group:"",topic:"", filter:"all", count:10});
  const url = new URL(location.href);
  const resetCode = url.searchParams.get("reset_code") || url.searchParams.get("resetCode") || new URLSearchParams(url.hash.slice(1)).get("reset_code");
  let token = demo ? "" : localStorage.getItem(key);
  let adminToken = demo ? "" : sessionStorage.getItem(adminKey);
  if(!demo) localStorage.removeItem(adminKey);
  let view = resetCode ? "reset" : "home", data, admin, sessionId, qid, busy = false;
  let filters = defaults(), queueTab="under_review", message="", nomination=false, reviewOnly=false;
  let lastHeld="";
  if(resetCode && !demo) {
    token = adminToken = "";
    localStorage.removeItem(key);
    localStorage.removeItem(adminKey); sessionStorage.removeItem(adminKey);
    history.replaceState(null,"",location.pathname);
  }
  const request = async (path,body) => {
    if(demo) return demo.request(path,body);
    const headers = {"Content-Type":"application/json"};
    if(adminToken) headers["X-Admin-Token"]=adminToken;
    if(token) headers.Authorization=`Bearer ${token}`;
    const response = await fetch(`/beta/api/${path}`,{method:body?"POST":"GET",headers,body:body?JSON.stringify(body):undefined});
    const result = await response.json();
    if(!response.ok) {
      const e = new Error(result.error || "Unable to complete the request.");
      e.status = response.status;
      throw e;
    }
    return result;
  };
  async function refresh() {
    if(adminToken || demo?.role() === "admin") {
      admin = await request("admin/summary");
      data = null;
    } else {
      data = await request("questions");
      admin = null;
    }
  }
  function signOut() {
    if(!demo) {
      localStorage.removeItem(key);
      localStorage.removeItem(adminKey); sessionStorage.removeItem(adminKey);
    }
    data = admin = token = adminToken = sessionId = qid = null;
    nomination = reviewOnly = false;
    filters=defaults();
    lastHeld = "";
    view = "login";
  }
  async function boot() {
    try {
      if(demo ? demo.role()!=="welcome" : token || adminToken) {
        await refresh();
        view = admin ? "queue" : "home";
      }
    } catch(e) {
      if(e.status===401) signOut();
      message=e.status===401?"Your session expired. Sign in again.":e.message;
    }
    render();
  }
  function layout() {
    const nav = admin ? [["queue","Review queue"],["tools","Bank & exports"],["methods","How it works"]]
      : data ? [["practice","Practice"],["progress","Progress"],["feedback","My feedback"],["methods","How it works"]]
      : demo ? [["methods","How it works"],["login","Sign in"]] : [["methods","How it works"],["login","Sign in"],["register","Register"]];
    if(!admin) nav.unshift(["home","Home"]);
    const active = view==="quiz" ? "practice" : view;
    const screen = {home,practice,quiz,progress,feedback,methods,queue,tools,summary:summaryPage}[view] || welcome;
    return `${demo?demo.bar():""}
      <header><div class="wrap nav">
        ${btn(admin?"queue":"home",`<span class="emblem"><img src="assets/emsqbank-logo.png" alt=""></span><strong>EMS<span>qbank</span></strong><span class="pilot-label">Beta</span>`,"brand",'aria-label="EMSqbank home"')}
        <nav aria-label="Main">${nav.map(([k,t])=>btn(k,t,"navlink", k===active?'aria-current="page"':"")).join("")}</nav>
        ${admin||data?btn("logout",demo?"Sign-in page":"Sign out","quiet signout"):""}
      </div></header>
      <main class="${view==="home"?"landing":"wrap"}" id="main" tabindex="-1">
        ${message?`<div class="notice" role="status">${escape(message)}</div>`:""}
        <div id="error" role="alert"></div>
        ${screen()}
      </main>
      <footer class="wrap"><div><strong>EMSqbank</strong> · Independent EMS Medicine board preparation</div>
        <p><a href="/web/">Original EMSqbank</a> · Beta practice and votes are stored separately.</p>
        <p>Questions are AI-assisted drafts under community review. Check the cited sources before applying an answer to patient care.</p>
        <p>This website contains the views of its authors and does not reflect the official views of any branch of the military, the Department of War, or Brooke Army Medical Center.</p>
      </footer>`;
  }
  function render(target) {
    root.innerHTML = layout();
    if(target) {
      const el = document.getElementById(target);
      if(el) {
        el.focus({preventScroll:true});
        el.scrollIntoView({block:target==="main"?"start":"nearest"});
      }
    }
  }
  function alertUser(text) {
    const box = root.querySelector(".inline-error") || document.getElementById("error");
    box.textContent = text;
    box.scrollIntoView({block:"nearest"});
  }
  const formInput = (label,name,type="text",extra="") => `<label>${label}<input name="${name}" type="${type}" required ${extra}></label>`;
  const association = `<div class="association"><img src="assets/bamc-fellowship-logo.png" alt="">In association with the SAUSHEC Military EMS &amp; Disaster Medicine Fellowship Program</div>`;
  function welcome() {
    const titles = {login:"Welcome back",register:"Create an account",admin:"Administrator access",forgot:"Reset your password",reset:"Set a new password"};
    const newAccount=view==="register", email=["login","register","forgot"].includes(view);
    const label = {register:"Create account",forgot:"Send reset link",reset:"Update password"}[view] || "Sign in";
    return `<section class="welcome">
      <div class="intro"><p class="eyebrow">EMS Medicine · Board review</p>
        <h1>Study for the boards.<br>Help write a better question.</h1>
        <p>Work through a case, read the explanation and check the source. If two choices seem right, tell us what would let you distinguish between them.</p>
        ${btn("methods",`How community review works ${icon("next")}`,"inverse")}
      </div>
      <div class="card auth"><h2>${titles[view]}</h2>
        ${newAccount || view==="login"?`<p>Beta accounts are separate. ${newAccount?"Use your EMSqbank access code to join.":"New to the beta? "+btn("register","Create a beta account","quiet")}</p>`:""}
        ${demo?`<p>Try a learner account or review the nominations as an administrator. Everything in this preview stays in your browser.</p>
          ${btn("persona","Try as Learner 1","primary",'data-value="1"')} ${btn("persona","Open review queue","",'data-value="admin"')}`:
        `<form data-form="auth">
          ${email?formInput("Email","email","email",'autocomplete="email"'):""}
          ${view==="reset"?formInput("Reset code","resetCode","text",`value="${escape(resetCode||"")}"`):""}
          ${view==="admin"?formInput("Admin token","adminToken","password",'autocomplete="off"'):view==="forgot"?"":formInput("Password","password","password",`autocomplete="${newAccount||view==="reset"?"new-password":"current-password"}" minlength="8"`)}
          ${newAccount?`${formInput("Access code","accessCode")}<small>Use at least eight characters for your password. <a href="mailto:Evan.m.baines@gmail.com?subject=EMSqbank%20access%20request">Request an access code</a></small>`:""}
          <div class="inline-error" role="alert"></div>
          <button class="primary">${label} ${icon("next")}</button>
        </form>
        <div class="spread">${view==="login"?btn("forgot","Forgot password?","quiet")+btn("admin","Admin","quiet"):btn("login","Back to sign in","quiet")}</div>`}
      </div>
      </section>
      ${association}`;
  }
  function methods() {
    return `<article class="card prose"><p class="eyebrow">How it works</p>
      <h1>What makes a question worth keeping?</h1>
      <p>A difficult question can teach you something you missed. A poorly written question can leave you trying to guess what the author meant. We need your help telling the two apart.</p>
      <h2>Answer first</h2>
      <p>Read the explanation and the source after you answer. Every learner can vote, whether or not they have taken the boards. Only you can see your own votes here. We withhold the tally so you can form your own opinion.</p>
      <h2>Keep it or nominate it for review</h2>
      <p>Choose <b>Keep</b> if the question is fair as written. Choose <b>Nominate for review</b> if you think it should come out of practice. Pick the issues and explain what needs to change. A page number, a better source or a detail missing from the stem can help us fix it. You can also move on without voting.</p>
      <div class="rule"><b>Two or more learners must nominate the question, and nominations must account for at least half of all votes.</b>
      <p>Two nominations and two keeps send it to review. Two nominations and three keeps leave it in practice. Each account has one vote per round. Your answer and your score never count as votes.</p></div>
      <h2>What happens next?</h2>
      <p>Once a question crosses the threshold, it leaves practice while we check the concern against the source. We can restore it for a fresh round or retire it and develop a revision. Previous beta votes, reasons and answers remain on file. You can follow your nominations under My feedback.</p>
      <h2>Where the questions come from</h2>
      <p>The outline follows <a href="https://doi.org/10.1080/10903127.2026.2692037" target="_blank" rel="noopener noreferrer">The 2026 Core Content of Emergency Medical Services Medicine</a>. We use textbooks, professional guidance, research and regulatory sources to draft questions with AI assistance. The answer key can be wrong. Being in practice does not imply physician approval.</p>
      <p>We use answers to assess difficulty and see which choices learners select. Administrators can review and export your comments to guide question revisions and improve future drafts. Leave out names, patient information and identifying details.</p>
      ${btn(admin?"queue":data?"practice":"home",admin?"Return to review":data?"Build a quiz":"Back to home","primary")}
    </article>`;
  }


  const sessions = () => Object.values(data.sessions).sort((a,b)=>b.updatedAt.localeCompare(a.updatedAt));
  const question = id => data.questions.find(q=>q.record_id===id);
  const myVote = q => data.contributions.find(v=>v.record_id===q.record_id && v.round===q.round);
  const available = s => s.questionIds.filter(id=>{
    const q=question(id);
    return q && (!s.rounds?.[id] || s.rounds[id]===q.round);
  });
  const attempt = (s,id) => s.answers?.[id] || data.progress[id]?.history?.find(a=>a.quizSessionId===s.quizSessionId);
  const pending = s => available(s).filter(id=>!attempt(s,id));
  const unfinishedQuiz = () => sessions().find(s=>s.status!=="finished" && pending(s).length);
  const meter = (n,d) => `<progress max="${d||1}" value="${n}" aria-label="${n} of ${d}"></progress>`;
  const pageTitle = (label,heading,desc) => `<div class="heading"><p class="eyebrow">${label}</p><h1>${heading}</h1><p>${desc}</p></div>`;
  function home() {
    const open=data && unfinishedQuiz();
    const reviewCount=data ? Math.min(5,data.questions.filter(q=>!myVote(q)).length) : 0;
    let actions, hint;
    if(open) {
      actions=btn("resume",`Resume quiz ${icon("next")}`,"start-study",`data-value="${escape(open.quizSessionId)}"`)
        +btn("practice","Build another quiz","inverse");
      hint=`${icon("clock")} ${plural(pending(open).length,"question")} left in your quiz`;
    } else if(data) {
      actions=btn("practice",`Start practicing ${icon("next")}`,"start-study")+btn("methods","How it works","inverse");
      hint=`${icon("book")} ${plural(data.questions.length,"question")} available for practice`;
    } else if(demo) {
      actions=btn("persona",`Try a learner account ${icon("next")}`,"start-study",'data-value="1"')+btn("methods","How it works","inverse");
      hint="This preview uses test accounts.";
    } else {
      actions=btn("register",`Create an account ${icon("next")}`,"start-study")+btn("login","Sign in","inverse");
      hint=`Use your EMSqbank access code to create a separate beta account. <a href="mailto:Evan.m.baines@gmail.com?subject=EMSqbank%20access%20request">Request one</a>`;
    }
    const contribute = reviewCount ? btn("community",`Review ${plural(reviewCount,"question")} ${icon("next")}`,"review-start")
      : data ? btn("feedback",`View my feedback ${icon("next")}`,"review-start")
      : btn("login",`Sign in to contribute ${icon("next")}`,"review-start");
    return `<section class="masthead" aria-labelledby="home-title">
        <div class="wrap">
          <p class="eyebrow"><svg aria-hidden="true" width="46" height="20" viewBox="0 0 46 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M0 11h10l3-4 4 7 5-13 5 18 4-11 3 3h12"/></svg>2026 EMS Medicine Core Content</p>
          <h1 id="home-title">EMS Medicine<br>board review</h1>
          <p class="lead">We’re building a question bank for physicians studying for the EMS boards. Work through a case, check the source and tell us when a question needs work.</p>
          <div class="row">${actions}</div>
          <p class="home-note">${hint}</p>
        </div>
      </section>
      <section class="participate" aria-labelledby="participate-title">
        <div class="wrap">
          <div>
            <p class="eyebrow">Community review</p>
            <h2 id="participate-title">Could you defend two answers?</h2>
            <p>We use AI to draft questions, and sometimes the key is wrong or the case leaves out a detail that matters. After you answer, read the explanation and the cited source.</p>
            <p>You can vote to keep the question, nominate it for review with a reason, or skip the vote. We use your comments to revise the question and improve future drafts.</p>
            ${contribute}
          </div>
          <div class="example">
            <h3>${icon("flag")} Example nomination</h3>
            <blockquote>“I could make a case for either hospital. How much longer would it take to get to the trauma center?”</blockquote>
            <p>We pull a question from practice for review when <strong>at least two learners</strong> nominate it and those nominations make up <strong>at least half of all votes</strong>.</p>
            ${btn("methods",`See how votes count ${icon("next")}`,"quiet")}
          </div>
        </div>
      </section>
      ${data ? domains() : ""}
      <div class="wrap">${association}</div>`;
  }
  function domains() {
    const counts=new Map();
    for(const q of data.questions) {
      if(q.domain) counts.set(q.domain,(counts.get(q.domain)||0)+1);
    }
    if(!counts.size) return "";
    const items=[...counts.entries()].sort(([a],[b])=>a.localeCompare(b)).map(([domain,n])=>
      btn("domain",`<span>${escape(titleCase(domain))}</span><span>${plural(n,"question")} ${icon("next")}</span>`,"domain-link",`data-value="${escape(domain)}"`));
    return `<section class="wrap home-domains" aria-labelledby="domain-title">
      <h2 id="domain-title">Practice by domain</h2>
      <div>${items.join("")}</div>
    </section>`;
  }

  function choices() {
    let rows = data.questions;
    const selects = [["domain","Domain","All domains"],["topic_group","Section","All sections"],["topic","Topic","All topics"]].map(([k,t,all])=>{
      const values = [...new Set(rows.map(q=>q[k]).filter(Boolean))].sort();
      if(!values.includes(filters[k])) filters[k]="";
      if(filters[k]) rows=rows.filter(q=>q[k]===filters[k]);
      return `<label>${t}<select data-filter="${k}">${option("",all,filters[k])}${values.map(x=>option(x,titleCase(x),filters[k])).join("")}</select></label>`;
    });
    rows=rows.filter(q=>{
      const p=data.progress[q.record_id];
      return {all:true,unseen:!p,missed:p?.correct===false,correct:p?.correct===true,
        community:!myVote(q)}[filters.filter];
    });
    return {rows,selects};
  }
  function practice() {
    const {rows,selects} = choices(), n=rows.length;
    const answered=data.questions.filter(q=>data.progress[q.record_id]);
    const right=answered.filter(q=>data.progress[q.record_id].correct).length;
    const open=unfinishedQuiz();
    const count=Math.min(n,filters.count);
    const selection = [["all","All questions"],["unseen","Unseen"],["missed","Previously missed"],["correct","Previously correct"],["community","Community review"]];
    return `${pageTitle("EMS Medicine · Board review","Practice questions","Choose a topic, revisit missed questions or help review the bank.")}
      ${open?`<section class="resume spread"><span>${icon("clock")} <strong>Quiz in progress</strong> &nbsp; ${plural(pending(open).length,"question")} left</span>
        ${btn("resume","Resume quiz "+icon("next"),"small",`data-value="${escape(open.quizSessionId)}"`)}</section>`:""}
      <div class="columns">
        <section class="card builder">
          <div class="spread"><h2>Build a quiz</h2>${btn("clear","Reset","quiet")}</div>
          <form data-form="start">
            <fieldset><legend>Number of questions</legend>
            <div class="segments">${[5,10,20,40].map(c=>btn("count",c,"",`aria-pressed="${filters.count===c}" data-value="${c}"`)).join("")}
              <input name="size" type="number" min="1" max="${Math.max(n,data.questions.length,1)}" step="1" placeholder="Custom" aria-label="Custom number of questions" value="${[5,10,20,40].includes(filters.count)?"":filters.count}"></div>
            </fieldset>
            <label>Question pool<select data-filter="filter">${selection.map(([k,t])=>option(k,t,filters.filter)).join("")}</select></label>
            ${filters.filter==="community"?`<p class="hint">Prioritizes questions that need another independent opinion. You won’t see anyone else’s vote.</p>`:""}
            <div class="fields">${selects.join("")}</div>
            <div class="spread bottom"><small>${plural(n,"question")} available</small><button class="primary" id="start" ${n?"":"disabled"}>Start quiz ${icon("next")}</button></div>
            <small id="cap" ${n && filters.count>n?"":"hidden"}>This set includes all ${count} matching questions.</small>
          </form>
        </section>
        <aside>
          <section class="card stats">
            <h3>${icon("chart")} Your progress</h3>
            <div class="metrics"><div><strong>${answered.length}<span> / ${data.questions.length}</span></strong>Answered</div><div><strong>${pct(right,answered.length)}</strong>Correct</div></div>
            ${meter(answered.length,data.questions.length)}
            ${btn("progress","View progress "+icon("next"),"quiet")}
          </section>
          <section class="card help">
            <h3>${icon("people")} Community review</h3>
            <p>After you answer, vote to keep the question or explain why it should come out of practice.</p>
            <p>It goes to review with <strong>at least 2 nominations</strong> and <strong>50% or more</strong> of votes in favor of review.</p>
            ${btn("community","Try a review set "+icon("next"),"quiet")}
          </section>
        </aside>
      </div>`;
  }
  function voteBox(q,record) {
    const v=myVote(q);
    if(lastHeld===q.record_id || v) return `<div class="saved" tabindex="-1" id="vote">${icon("check")} ${lastHeld===q.record_id?"Sent to review. This question is now out of practice.":v.choice==="keep"?"You voted to keep this question.":"You nominated this question for review."}</div>`;
    if(record.round!==q.round) return `<p class="muted">Answer the current version in a new quiz to vote.</p>`;
    return `<div class="ballot" id="vote" tabindex="-1">
      <h3>${icon("people")} Should we keep this question?</h3>
      ${nomination?`
        <form data-form="nominate">
          <fieldset><legend>What needs to change? Select all that apply.</legend>
          <div class="checks">${Object.entries(data.reason_labels).map(([k,t])=>`<label><input type="checkbox" name="reason" value="${escape(k)}">${escape(t)}</label>`).join("")}</div></fieldset>
          <label>Why should this question come out of practice?
            <textarea rows="3" maxlength="1600" required name="note" placeholder="Point to a missing detail, a competing answer or a better source."></textarea></label>
          <small>Comments go to the project team. Omit patient details and identifying information.</small>
          <div class="inline-error" role="alert"></div>
          <div class="row"><button class="primary">Submit nomination</button>${btn("cancel","Cancel","quiet")}</div>
        </form>`:
        `<p>Voting is optional. Your answer does not count as a vote.</p>
        <div class="row">${btn("keep",icon("check")+" Keep","keep")}${btn("nominate",icon("flag")+" Nominate for review")}</div>`}
    </div>`;
  }
  function quiz() {
    const s=data.sessions[sessionId], q=question(qid);
    if(!s || !q) return `<section class="card"><h2>Question unavailable</h2><p>This question has left practice. Your previous answers are saved.</p>${btn("practice","Back to practice","primary")}</section>`;
    const a=attempt(s,qid), ids=available(s), pos=ids.indexOf(qid);
    const order = s.answerOrders?.[qid] || a?.displayOrder || Object.keys(q.options).sort();
    const remaining=pending(s);
    const keyLetter = String.fromCharCode(65+order.indexOf(q.answer));
    const last=pos===ids.length-1;
    let next = a ? "Next question" : "Skip";
    if(reviewOnly) next = last ? "Back to progress" : "Next question";
    else if(!remaining.length) next = "Finish quiz";
    else if(last && (remaining.length>1 || a)) next = "Next unanswered";
    return `<div class="quiz-head spread"><div>
          <p class="eyebrow">${reviewOnly?"Quiz review":"Practice quiz"}</p>
          <h2>Question ${pos+1} <span>of ${ids.length}</span></h2>
        </div>${reviewOnly?btn("progress","Back to progress"):btn("pause",icon("pause")+" Pause quiz","quiet")}</div>
      <div class="quiz-layout">
        <article class="card question">
        <form data-form="answer">
          <fieldset><legend class="stem">${escape(q.stem)}</legend>
          <div class="options">${order.map((k,i)=>{
            const good=a&&q.answer===k, bad=a&&!good&&a.selected===k;
            return `<label class="option ${good?"right":bad?"wrong":""}">
              <input type="radio" name="answer" value="${escape(k)}" required ${a||reviewOnly?"disabled":""} ${a?.selected===k?"checked":""}>
              <span class="letter">${String.fromCharCode(65+i)}</span><span>${escape(q.options[k])}</span>
              ${good?icon("check"):bad?icon("close"):""}</label>`;
          }).join("")}</div></fieldset>
          ${a?`<div class="explanation ${a.correct?"correct":"incorrect"}" id="result" tabindex="-1">
            <h3>${icon(a.correct?"check":"close")} ${a.correct?"Correct":"Incorrect"} · Keyed answer ${escape(keyLetter)}</h3>
            <p>${escape(q.rationale||"No explanation is available for this item.")}</p>
            <div class="source"><strong>${icon("book")} Source</strong><p>${escape(q.citation||"No citation supplied")}</p>
            <small>${escape(q.content_id)} · ${escape(q.topic_group)} · ${escape(q.topic)}</small></div>
          </div>`:reviewOnly?`<p>You skipped this question.</p>`:`<button class="primary">Submit answer ${icon("next")}</button>`}
        </form>
        ${a?voteBox(q,a):""}
        <div class="spread bottom">
          ${btn("prev",icon("back")+" Previous","quiet",pos===0?"disabled":"")}
          ${btn("next",next+" "+icon("next"),a||reviewOnly?"primary":"quiet",!a&&!reviewOnly&&ids.length===1?"disabled":"")}
        </div></article>
        <aside class="card navigator">
          <div class="spread"><h3>Your quiz</h3><small>${ids.length-remaining.length} / ${ids.length}</small></div>
          ${meter(ids.length-remaining.length,ids.length)}
          <div class="numbers">${ids.map((id,i)=>{
            const rec=attempt(s,id);
            return btn("jump",i+1,rec?rec.correct?"right":"wrong":"",`data-value="${i}" aria-label="Question ${i+1}, ${rec?rec.correct?"correct":"incorrect":"unanswered"}" ${id===qid?'aria-current="step"':""}`);
          }).join("")}</div>
          ${s.questionIds.length!==ids.length?`<p class="hint">Withdrawn questions are hidden. Your recorded answers are saved.</p>`:""}
          ${reviewOnly?btn("progress","End review","quiet"):btn("finish",remaining.length?"Finish early":"Finish quiz","full")}
          ${!reviewOnly?`<p class="hint">Two or more nominations and at least half the votes send a question to review.</p>`:""}
        </aside>
      </div>`;
  }
  function sessionRow(s) {
    const closed=s.status==="finished" || !pending(s).length;
    return `<div class="list-row"><div><b>${plural(s.questionIds.length,"question")}</b> · ${escape(date(s.updatedAt))}<small>${s.correctCount} of ${s.answeredCount} answered correctly · ${s.questionIds.length-s.answeredCount} unanswered</small></div>
      ${available(s).length?btn(closed?"review":"resume",closed?"Review":"Resume","small",`data-value="${escape(s.quizSessionId)}"`):"<small>Questions withdrawn</small>"}</div>`;
  }
  function summaryPage() {
    const s=data.sessions[sessionId];
    return `<article class="card prose"><p class="eyebrow">Quiz complete</p><h1>${s.correctCount} of ${s.answeredCount} correct</h1>
      <p>${plural(s.questionIds.length-s.answeredCount,"question")} unanswered. Skipped questions do not affect your score.</p>
      <div class="row">${available(s).length?btn("review","Review answers","",`data-value="${escape(sessionId)}"`):""}
      ${btn("practice","Build another quiz","primary")}</div></article>`;
  }
  function progress() {
    const totals={};
    for(const q of data.questions){
      const group=totals[q.topic_group] ||= {all:0,answered:0,correct:0};
      group.all++;
      const a=data.progress[q.record_id];
      if(a) {group.answered++; if(a.correct)group.correct++;}
    }
    const missed=data.questions.filter(q=>data.progress[q.record_id]?.correct===false);
    return `${pageTitle("Practice history","Your progress","Section scores use your most recent answer to each question still in practice. Quiz scores keep the original results.")}
      <div class="columns"><section class="card"><div class="spread"><h2>By section</h2>${missed.length?btn("missed",`Retry missed (${missed.length})`,"small"):""}</div>
        ${Object.keys(totals).sort().map(k=>{
          const g=totals[k];
          return `<div class="list-row"><div><b>${escape(k)}</b><small>${g.answered} of ${g.all} answered</small></div><strong>${pct(g.correct,g.answered)}</strong></div>`;
        }).join("")}
      </section><aside class="card"><h2>Quizzes</h2>${sessions().map(sessionRow).join("")||`<p>No attempts yet.</p>${btn("practice","Build a quiz","primary")}`}</aside></div>`;
  }
  function feedback() {
    const votes=data.contributions;
    const n=votes.filter(v=>v.choice==="nominate").length;
    return `${pageTitle("Community review","My feedback","Track what happened to questions you voted on. Only your own comments appear here.")}
      <section class="card"><div class="spread"><h2>${plural(votes.length,"vote")} · ${plural(n,"nomination")}</h2>${btn("refresh","Refresh","small")}</div>
      <p class="hint">Across the bank, ${plural(data.counts.in_review,"question")} ${data.counts.in_review===1?"is":"are"} currently in review.</p>
      ${votes.map(v=>`<div class="list-row"><div><small>${v.choice==="keep"?"Keep":"Nominated"} · ${escape(date(v.at))}</small><b>${escape(v.title||v.record_id)}</b>
        ${v.note?`<p>${escape(v.note)}</p>`:""}</div>${tag(v.status)}</div>`).join("")||
        `<p>Once you’ve answered a question, you can vote to keep it or explain why it needs review.</p>${btn("community","Try a review set","primary")}`}</section>`;
  }


  function roundPanel(r,i) {
    const q=r.question, flags=r.votes.filter(v=>v.choice==="nominate");
    return `<details class="card review" ${i===0&&r.status==="under_review"?"open":""}>
      <summary><div><small>${escape(q.topic_group)} · ${escape(q.record_id)}</small>
        <h3>${escape(q.title||q.topic||q.question_id)}</h3>
        <span>${r.nominations} of ${r.total} nominated (${pct(r.nominations,r.total)}) · ${r.keep} keep</span>
      </div>${tag(r.status)}</summary>
      <div class="review-content">
      <p class="stem">${escape(q.stem)}</p>
      ${Object.entries(q.options).map(([letter,text])=>`<p class="review-answer ${letter===q.answer?"right":""}"><strong>${escape(letter)}</strong> ${escape(text)} ${letter===q.answer?" (key)":""}</p>`).join("")}
      <p>${escape(q.rationale)}</p><p class="muted">${escape(q.citation)}</p>
      <h3>Reasons for review</h3>
      ${flags.map(f=>`<blockquote><b>${f.reasons.map(k=>escape(admin.community.reason_labels[k])).join(" · ")}</b>
        <p>${escape(f.note)}</p>${f.display_order?.length?`<small>Learner saw options in this order: ${escape(f.display_order.join(", "))}</small>`:""}</blockquote>`).join("")||"<p>No nominations.</p>"}
      ${r.resolution?`<p><strong>Decision</strong> · ${escape(r.resolution.note)}</p>`:""}
      ${r.status==="under_review"?`<form data-form="resolve">
        <input type="hidden" name="recordId" value="${escape(q.record_id)}"><input type="hidden" name="round" value="${escape(r.round)}">
        <label>Decision note<textarea name="note" rows="2" maxlength="1600" required placeholder="What did you verify, and what should change?"></textarea></label>
        <p class="hint">Restoring starts a fresh round. Retiring keeps this version out of practice. Both preserve the feedback.</p>
        <div class="row"><button class="primary" name="action" value="restore">Restore to practice</button><button name="action" value="retire">Retire this version</button></div>
      </form>`:""}
      </div></details>`;
  }
  const downloadButton = (kind,label) => btn("download",icon("download")+label,"small",`data-value="${kind}"`);
  function queue() {
    const rows=admin.community.rounds, groups={
      under_review:rows.filter(r=>r.status==="under_review"),
      open:rows.filter(r=>r.status==="open"&&r.nominations),
      closed:rows.filter(r=>r.status!=="open"&&r.status!=="under_review")
    };
    return `${pageTitle("Administrator · "+escape(admin.community.mode),"Review queue","Check each concern against the cited source before deciding whether to return the question to practice.")}
      <section class="spread tools"><div class="row">
        ${[["under_review","In review"],["open","Below threshold"],["closed","History"]].map(([k,t])=>btn("queue-tab",`${t} (${groups[k].length})`,"small",`aria-pressed="${queueTab===k}" data-value="${k}"`)).join("")}
      </div><div class="row">${btn("refresh",icon("reset")+" Refresh","small")}${downloadButton("community","Export feedback")}</div></section>
      ${groups[queueTab].map(roundPanel).join("")||`<section class="card empty">${icon("flag")}<h2>${queueTab==="under_review"?"No questions waiting for review":queueTab==="open"?"No outstanding nominations":"No completed reviews yet"}</h2>
        <p>A question leaves practice when at least two learners nominate it and their nominations make up at least 50% of votes.</p>
        ${demo?`<p>Try the shared question as Learner 1 and Learner 2. Nominate it from both accounts, then return here.</p>`:""}</section>`}`;
  }
  function tools() {
    const all=admin.community.rounds;
    const reasonCounts={};
    all.forEach(r=>Object.entries(r.reasons).forEach(([k,n])=>reasonCounts[k]=(reasonCounts[k]||0)+n));
    const p=admin.pool_counts;
    return `${pageTitle("Administrator","Bank & exports","Use the comments, selected answers and source citations to refine future questions. Review free text before sharing an export.")}
      <section class="columns"><div class="card"><h2>Community feedback</h2>
        <div class="metrics"><div><strong>${(p.voting||0)+(p.accepted||0)}</strong>In practice</div>
        <div><strong>${all.reduce((n,r)=>n+r.total,0)}</strong>Total votes</div>
        <div><strong>${p.under_review||0}</strong>In review</div></div>
        ${Object.entries(reasonCounts).sort((a,b)=>b[1]-a[1]).map(([k,n])=>`<div class="list-row"><span>${escape(admin.community.reason_labels[k])}</span><b>${n}</b></div>`).join("")||"<p>Issue counts will appear here as learners nominate questions.</p>"}
        <div class="row bottom">${downloadButton("community","Community feedback")}${demo?"":downloadButton("llm-feedback","Full revision file")}</div>
      </div><aside><section class="card"><h3>Question bank</h3>
        <p>${admin.activity.learner_total_attempts} answer attempts · ${admin.accounts} accounts</p>
        ${["paused","retired","rejected"].map(k=>`<div class="list-row">${tag(k)}<b>${p[k]||0}</b></div>`).join("")}
        ${demo?`<p class="hint">The preview uses local sample accounts and a subset of questions. Imports and historical exports are available on the server.</p>`:
        `<p class="hint">Old evaluator reviews and learner flags are kept separately from community votes.</p>`}
      </section></aside></section>
      ${demo?"":`<section class="card spaced"><h2>Data exports</h2>
        <p>These exports include beta activity only. Earlier reviews remain on the original site.</p>
        <div class="row">${[["summary","Summary"],["lifecycle","Lifecycle"],["concepts","Concepts"],["generation-feedback","Generation feedback"],["publication","Legacy publication data"]].map(([k,t])=>downloadButton(k,t)).join("")}</div></section>
        <section class="card spaced"><h2>Import a question batch</h2>
        <form data-form="import"><div class="fields">${formInput("Source label","sourceLabel")}${formInput("Batch ID","batchId")}
        ${formInput("Question file","file","file",'accept=".json"')}</div>
        <label class="checkbox"><input type="checkbox" name="activate">Make available for practice immediately</label>
        <button class="primary">Import batch</button></form></section>`}`;
  }
  async function saveExport(kind) {
    const result=kind==="summary"?admin:await request("admin/export-"+kind);
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:"application/json"}));
    link.download=`ems_${kind}_${new Date().toISOString().slice(0,10)}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(()=>URL.revokeObjectURL(link.href),1500);
  }
  function changeQuiz(s,id,review=false) {
    data.sessions[s.quizSessionId]=s;
    sessionId=s.quizSessionId;
    qid=id;
    view="quiz";
    reviewOnly=review;
    nomination=false;
    lastHeld="";
  }
  async function start(shared=false) {
    const pool=choices().rows;
    const rows=shared ? [question(demo.shared())].filter(Boolean)
      : (filters.filter==="community"?pool:shuffle(pool)).slice(0,filters.count);
    if(!rows.length) throw new Error("Choose a pool with available questions.");
    const answerOrders={};
    for(const q of rows) {
      // Preserve letter references in authored explanations and learner comments.
      const letters=Object.keys(q.options).sort();
      answerOrders[q.record_id]=q.shuffle && !shared ? shuffle(letters) : letters;
    }
    const session={quizSessionId:uid(),questionIds:rows.map(q=>q.record_id),answerOrders,
      requestedCount:rows.length,filter:filters.filter,domain:filters.domain||"all",
      topicGroup:filters.topic_group||"all",topic:filters.topic||"all"};
    const res=await request("learner-session",{action:"create",session});
    changeQuiz(res.session,rows[0].record_id);
  }
  async function closeSession(action) {
    const res=await request("learner-session",{action,quizSessionId:sessionId});
    data.sessions[sessionId]=res.session;
    if(action==="pause"){view="practice";message="Quiz paused. Your answers are saved.";}
    else view="summary";
    await refresh();
  }
  async function ballot(choice,reasons=[],note="") {
    const q=question(qid);
    const res=await request("vote",{recordId:qid,round:q.round,choice,reasons,note});
    data.contributions.unshift({record_id:qid,round:q.round,choice,reasons,note,title:q.title,
      status:res.status,at:new Date().toISOString()});
    if(res.status==="under_review") lastHeld=qid;
    nomination=false;
    render("vote");
  }
  async function navigate(action,value) {
    message="";
    if(action==="download") return saveExport(value);
    if(action==="persona"||action==="reset-preview"||(action==="logout"&&demo)) {
      if(action==="reset-preview"&&!confirm("Clear this preview’s test answers and votes in this browser?"))return;
      demo.select(action==="logout"?"welcome":value,action==="reset-preview");
      signOut();
      queueTab="under_review";
      await boot();
      window.scrollTo(0,0);
      return;
    }
    if(action==="keep") return ballot("keep");
    if(action==="nominate"||action==="cancel") {
      nomination=action==="nominate";
      render("vote");
      return;
    }
    if(action==="logout"){ signOut(); }
    else if(action==="refresh") await refresh();
    else if(action==="queue-tab"){queueTab=value;render();return;}
    else if(action==="clear"||action==="count") {
      if(action==="clear")filters=defaults();else filters.count=Number(value);
      render();return;
    }
    else if(action==="domain") {
      await refresh();
      if(data.questions.some(q=>q.domain===value)) {
        filters={...defaults(),domain:value};
        view="practice";
      } else message="This domain has no questions in practice right now.";
    }
    else if(action==="community"||action==="missed") {
      filters={...defaults(),filter:action,count:5};
      view="practice";
      await refresh();
      if(action==="community" && choices().rows.length) await start();
    }
    else if(action==="shared") {
      await refresh();
      if(question(demo.shared())) await start(true);
      else {view="practice";message="The shared question is out of practice. Switch to Admin to see its status.";}
    }
    else if(action==="pause") await closeSession("pause");
    else if(action==="finish") {
      if(pending(data.sessions[sessionId]).length&&!confirm("Finish now? Unanswered questions will be left unscored."))return;
      await closeSession("finish");
    }
    else if(action==="resume"||action==="review") {
      await refresh();
      const s=action==="resume"?(await request("learner-session",{action:"resume",quizSessionId:value})).session:data.sessions[value];
      const id=(action==="resume"&&pending(s)[0])||available(s)[0];
      if(!id){view="progress";message="This set no longer has questions in practice.";}
      else changeQuiz(s,id,action==="review");
    }
    else if(["next","prev","jump"].includes(action)) {
      const s=data.sessions[sessionId], ids=available(s), i=ids.indexOf(qid);
      let id=action==="jump"?ids[Number(value)]:ids[i+(action==="next"?1:-1)];
      if(action==="next"&&!reviewOnly) {
        const left=pending(s);
        if(!left.length) id=null;
        else if(!id)id=left.find(k=>k!==qid) || ids[0];
      }
      if(id){
        if(lastHeld && id!==lastHeld) data.questions=data.questions.filter(q=>q.record_id!==lastHeld);
        changeQuiz(s,id,reviewOnly);
      } else if(reviewOnly) view="progress";
      else await closeSession("finish");
    } else {
      if((data||admin)&&action!=="methods")await refresh();
      view=action;
      nomination=false;
    }
    render("main");
    window.scrollTo(0,0);
  }
  async function submit(form,el) {
    const fields=new FormData(form), body=Object.fromEntries(fields);
    message="";
    switch(form.dataset.form) {
      case "start":
        await start();
        break;
      case "answer": {
        const q=question(qid);
        const r=await request("learner-answer",{recordId:qid,selected:body.answer,quizSessionId:sessionId,round:q.round});
        data.progress[qid]=r.record;
        data.sessions[sessionId]=r.session;
        Object.assign(q,{answer:r.answer,rationale:r.rationale,citation:r.citation});
        render("result");
        return;
      }
      case "nominate":
        if(!fields.getAll("reason").length)throw new Error("Select at least one reason.");
        if(!body.note.trim())throw new Error("Add a short explanation.");
        return ballot("nominate",fields.getAll("reason"),body.note.trim());
      case "resolve":
        if(!body.note.trim())throw new Error("Record what you checked.");
        await request("admin/resolve",{...body,action:el.value});
        await refresh();
        message=el.value==="restore"?"Returned to practice for a fresh round.":"Version retired. Feedback saved.";
        break;
      case "import": {
        const questions=JSON.parse(await body.file.text());
        const r=await request("admin/import-questions",{questions,activate:fields.has("activate"),sourceLabel:body.sourceLabel,batchId:body.batchId});
        await refresh();
        message=`Imported ${r.added} questions. Skipped ${r.skipped} duplicates.`;
        break;
      }
      case "auth":
        if(view==="admin") {
          adminToken=body.adminToken.trim();
          try { await refresh(); } catch(e) { adminToken="";throw e; }
          sessionStorage.setItem(adminKey,adminToken);
          view="queue";
        } else if(view==="forgot"){
          const r=await request("request-password-reset",body);
          view="reset";
          message=r.message;
          render();
          if(r.resetCode) root.querySelector('[name="resetCode"]').value=r.resetCode;
          return;
        } else {
          const r=await request(view==="reset"?"reset-password":view,body);
          token=r.token;
          localStorage.setItem(key,token);
          await refresh();
          view="home";
        }
        break;
    }
    render();
    window.scrollTo(0,0);
  }
  async function run(callback) {
    if(busy)return;
    busy=true;
    root.setAttribute("aria-busy","true");
    try {await callback();}
    catch(e) {
      if(e.status===409 && (data||admin)) {
        await refresh();
        view=admin?"queue":"practice";
        message=e.message;render();
        window.scrollTo(0,0);
      } else if(e.status===401 && (data||admin)){
        signOut();message="Session expired. Please sign in again.";render();
      } else alertUser(e.message);
    }
    finally {busy=false;root.removeAttribute("aria-busy");}
  }
  root.addEventListener("submit",e=>{
    e.preventDefault();
    run(()=>submit(e.target,e.submitter));
  });
  root.addEventListener("click",e=>{
    const b=e.target.closest("button[data-go]");
    if(b)run(()=>navigate(b.dataset.go,b.dataset.value));
  });
  root.addEventListener("input",e=>{
    if(e.target.name==="size"){
      filters.count=e.target.valueAsNumber||10;
      root.querySelectorAll(".segments button").forEach(b=>b.setAttribute("aria-pressed","false"));
      document.getElementById("cap").hidden=filters.count<=choices().rows.length;
    }
  });
  root.addEventListener("change",e=>{
    if(e.target.name==="demo-role")return run(()=>navigate("persona",e.target.value));
    const k=e.target.dataset.filter;
    if(!k)return;
    filters[k]=e.target.value;
    if(k==="domain")filters.topic_group="";
    if(k==="domain"||k==="topic_group")filters.topic="";
    render();
    root.querySelector(`[data-filter="${k}"]`).focus({preventScroll:true});
  });
  boot();
})();
