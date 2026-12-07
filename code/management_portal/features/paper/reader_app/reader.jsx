import React, {useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {createPortal} from 'react-dom';
import {connectZotero, ZOTERO_URL} from './zotero_adapter.js';
import {useTranslation, TranslationPanel, TranslationResult} from './translation_panel.jsx';
import {readerOperations} from './reader_operations.js';
import {translateSelection} from './translation_client.js';
import {PaperChatMount} from './ai_panel.jsx';
const t=value=>window.PortalI18n.t(value);

// Article uses a native PDF.js selection, then the same panel, client and task as Paper.
export function mountSelectionTranslation(container, {selection, principal, isCurrent}) {
  const operations = readerOperations(principal, window.PortalToolClient);
  const root = createRoot(container);
  root.render(<TranslationPanel full sourceExpanded={false} selection={selection} mode="auto" isCurrent={isCurrent}
    request={(input, mode, operationId, signal) => translateSelection({
      selection: input, mode, operationId, signal, principal, operations,
    })} />);
  return () => root.unmount();
}

function ReaderSplit({content, width}) {
  const handle=useRef(null);
  useEffect(()=>{
    const node=handle.current, area=content.current, dialog=area.closest('dialog');
    const inherited=()=>Number(dialog.dataset.paperChatWidth);
    const limits=()=>{const total=area.clientWidth;return {min:Math.min(inherited(),260,Math.max(120,total*.4)),max:Math.max(inherited(),total-Math.min(320,total*.5)-7)};};
    const apply=value=>{if(dialog.classList.contains('is-embedded'))return;const {min,max}=limits();width.current=Math.min(max,Math.max(min,value));dialog.style.setProperty('--reader-ai-width',width.current+'px');node.setAttribute('aria-valuemin',Math.round(min));node.setAttribute('aria-valuemax',Math.round(max));node.setAttribute('aria-valuenow',Math.round(width.current));};
    const reset=()=>apply(inherited());
    apply(Number.parseFloat(dialog.style.getPropertyValue('--reader-ai-width'))||inherited());
    dialog.addEventListener('paper-reader-chat-width',reset);
    const cancel=()=>{node.dispatchEvent(new PointerEvent('pointercancel',{pointerId:active}));document.body.classList.remove('resizingReaderAI');};
    let active=0;
    const down=e=>{active=e.pointerId;};node.addEventListener('pointerdown',down);
    const unbind=window.PortalWorkbench.layout.bindSplitter({handle:node,axis:'x',direction:-1,bodyClass:'resizingReaderAI',min:()=>limits().min,max:()=>limits().max,readSize:()=>width.current,applySize:apply});
    const resize=new ResizeObserver(()=>apply(width.current));resize.observe(area);
    const lost=()=>{if(document.body.classList.contains('resizingReaderAI'))cancel();};
    node.addEventListener('lostpointercapture',lost);window.addEventListener('blur',cancel);
    const observer=new MutationObserver(()=>{if(area.closest('.is-embedded'))cancel();});observer.observe(area.closest('dialog'),{attributes:true,attributeFilter:['class']});
    return()=>{cancel();unbind();resize.disconnect();observer.disconnect();dialog.removeEventListener('paper-reader-chat-width',reset);window.removeEventListener('blur',cancel);node.removeEventListener('lostpointercapture',lost);node.removeEventListener('pointerdown',down);};
  },[]);
  return <div ref={handle} className="paperAISplitter" role="separator" aria-orientation="vertical" aria-label={t('调整 AI 侧栏宽度')} tabIndex={0}/>;
}

function Reader({paper, principal, operations, anchor, close, control, readingReady, frameReady, isCurrent, isFullscreen, enterFullscreen, chat}) {
  const [languageVersion,setLanguageVersion]=useState(0);
  useEffect(()=>{
    const changed=()=>setLanguageVersion(value=>value+1);
    window.addEventListener('portal:language-changed',changed);
    return()=>window.removeEventListener('portal:language-changed',changed);
  },[]);
  const frame = useRef(null), bridge = useRef(null), content = useRef(null), aiWidth = useRef(0);
  useEffect(()=>{frame.current?.closest('dialog')?.setAttribute('aria-label',t('全屏论文阅读'));},[languageVersion]);
  const [status, setStatus] = useState('正在打开论文…');
  const [failure, setFailure] = useState(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [selection, setSelection] = useState(null);
  const [mode, setMode] = useState('auto');
  const [popup, setPopup] = useState(null), [sidebarOpen, setSidebarOpen] = useState(false), [tab, setTab] = useState('ai');
  const sidebarOpenRef=useRef(false);
  sidebarOpenRef.current=sidebarOpen;
  const translation = useTranslation({selection, mode, isCurrent, request: (input, selectedMode, operationId, signal) => {
    if (!isFullscreen()) throw new Error('请进入全屏后翻译');
    return translateSelection({selection: input, mode: selectedMode, operationId, principal, signal, operations});
  }});
  const [discussion,setDiscussion] = useState(null);
  const openDiscussion=selection=>{
    if(!isCurrent()||!isFullscreen())return;
    setSidebarOpen(true);setTab('ai');
    if(selection){setDiscussion(selection);chat.addSelection(selection.text);}
  };
  useEffect(() => {
    const viewer = frame.current;
    viewer.inert = true;
    frameReady(viewer.contentWindow);
    const connection = connectZotero({operations, frame: viewer, paper, principal, ready: value => {
      viewer.inert = false;
      readingReady(value);
    },
      translateSelection: value => {if (isCurrent()) {
        const entering = !isFullscreen();
        enterFullscreen();
        setSelection(value);
        if (entering) setSidebarOpen(true);
        if(entering || sidebarOpenRef.current){setPopup(null);setTab('translation');value.dismissPopup?.();}
        else setPopup(value.popup);
      }},
      dismissTranslation: node => setPopup(current => current === node ? null : current),
      askSelection: value=>void openDiscussion(value),
      status: (message, error = null) => { setStatus(message); setFailure(error); }});
    bridge.current = connection;
    control(connection);
    frame.current.src = ZOTERO_URL;
    return () => { connection.dispose(); };
  }, [paper.id, loadAttempt]);
  function retry() {
    if (failure === 'load') {
      setFailure(null);
      setStatus('正在打开论文…');
      setLoadAttempt(value => value + 1);
    } else {
      void bridge.current?.retry();
    }
  }
  return <div className="paperReadingApp">
    <header className="paperReadingToolbar">
      <strong title={paper.title}>{paper.title}</strong>
      <button aria-pressed={sidebarOpen && tab === 'ai'} aria-expanded={sidebarOpen && tab === 'ai'} onClick={()=>sidebarOpen && tab === 'ai'?setSidebarOpen(false):openDiscussion()}>{t(sidebarOpen && tab === 'ai'?'收起 AI':'打开 AI')}</button>
      <button aria-pressed={sidebarOpen && tab === 'translation'} aria-expanded={sidebarOpen && tab === 'translation'} onClick={()=>{setSidebarOpen(!(sidebarOpen&&tab==='translation'));setTab('translation');setPopup(null);selection?.dismissPopup?.();}}>{t(sidebarOpen&&tab==='translation'?'收起翻译':'翻译')}</button>
      <a href={paper.pdf_url} target="_blank" rel="noopener noreferrer">{t('原始 PDF')}</a>
      <button onClick={() => close()}><span className="paperLayoutEnter">{t('全屏阅读')}</span><span className="paperLayoutExit">{t('退出全屏')}</span></button>
    </header>
    <div className="paperReadingStatus" data-empty={!status} role="status">
      {t(status)} {failure ? <button onClick={retry}>{t(failure === 'load' ? '重新加载' : '重试保存')}</button> : status && <button aria-label={t('关闭提示')} onClick={()=>setStatus('')}>×</button>}
    </div>
    {popup?.isConnected && !sidebarOpen && createPortal(<TranslationResult selection={selection} mode={mode} model={translation}
      expand={()=>{setSidebarOpen(true);setTab('translation');setPopup(null);selection?.dismissPopup?.();}} />, popup)}
    <div ref={content} className="paperReadingContent"><iframe key={loadAttempt} ref={frame} className="paperReadingViewer" title={t('论文全屏 PDF 阅读器')} />
      {sidebarOpen&&<ReaderSplit content={content} width={aiWidth} />}
      <aside className="paperReaderSidePanel" hidden={!sidebarOpen} aria-label={window.PortalI18n.t("阅读侧栏")}>
        <div className="paperReaderTab" role="region" aria-label={t('论文 AI 侧栏')} hidden={tab!=='ai'}>
          <PaperChatMount active={sidebarOpen && tab==='ai'} chat={chat} discussion={discussion} bridge={()=>bridge.current} isCurrent={isCurrent} />
        </div>
        <div className="paperReaderTab" role="region" aria-label={t('选区翻译')} hidden={tab!=='translation'}>
          {selection?<TranslationResult selection={selection} mode={mode} setMode={setMode} model={translation} full />:<p>{window.PortalI18n.t("选择论文中的文字开始翻译。")}</p>}
        </div>
      </aside>
    </div>
  </div>;
}

export function openReader({paper, principal, toolClient = window.PortalToolClient, anchor, onClose, onReady, container, chat, isCurrent = () => true}) {
  const previousFocus = document.activeElement;
  const dialog = document.createElement('dialog');
  dialog.className = 'paperReadingDialog'; dialog.setAttribute('aria-label', t('全屏论文阅读'));
  const inheritChatWidth=()=>{const width=chat.width();dialog.dataset.paperChatWidth=String(width);dialog.style.setProperty('--reader-ai-width',width+'px');dialog.dispatchEvent(new Event('paper-reader-chat-width'));};
  inheritChatWidth();
  document.body.append(dialog);
  const root = createRoot(dialog);
  let closed = false, closing = false, bridge;
  const instanceId = crypto.randomUUID();
  let sourceWindow;
  let fullscreen = !container, layoutTick;
  const applyGeometry = () => {
    // The iframe lives outside the mode's DOM to preserve its document/session.
    // Its old rectangle is not a visible host after navigation removes it.
    const target = container?.();
    const visible = isCurrent() && (fullscreen || Boolean(target?.isConnected && target.getClientRects().length));
    // Read geometry before writing styles. Hidden readers retain their session,
    // but must not keep invalidating document style on every animation frame.
    const rect = visible && !fullscreen ? target.getBoundingClientRect() : null;
    const geometry = visible ? (fullscreen
      ? {left: '0px', top: '0px', width: '100vw', height: '100dvh'}
      : {left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`, height: `${rect.height}px`}) : {};
    dialog.classList.toggle('is-embedded', !fullscreen);
    if (dialog.hidden !== !visible) dialog.hidden = !visible;
    const display = visible ? '' : 'none';
    if (dialog.style.display !== display) dialog.style.display = display;
    const inert = closing || !visible;
    if (dialog.inert !== inert) dialog.inert = inert;
    for (const [name, value] of Object.entries(geometry)) {
      if (dialog.style[name] !== value) dialog.style[name] = value;
    }
  };
  const layout = () => {
    if (closed) return;
    applyGeometry();
    layoutTick = requestAnimationFrame(layout);
  };
  const setFullscreen = value => {
    const entering = !!value && !fullscreen;
    if (entering) inheritChatWidth();
    fullscreen = !!value;
    bridge?.setFullscreen(fullscreen);
    // Apply the new bounds in the same turn as the sidebars. At embedded
    // width the two fullscreen sidebars can leave PDF.js with a zero-width view.
    applyGeometry();
    dialog.setAttribute('aria-modal', String(fullscreen));
    if (entering) dialog.dispatchEvent(new Event('paper-reader-chat-width'));
  };
  const escape = event => {
    if(event.key==='Escape'&&event.target.closest?.('.paperResearchTitleMenu'))return;
    if (container && fullscreen && event.key === 'Escape') {event.preventDefault(); event.stopPropagation(); setFullscreen(false);}
  };
  document.addEventListener('keydown', escape, true);
  // A browser unload cannot await the native save barrier. Keep the document
  // interactive when navigation is cancelled; in-app exits use close() first.
  const beforeUnload = event => {
    if (!closed && bridge?.needsLeaveConfirmation()) {event.preventDefault(); event.returnValue = '';}
  };
  window.addEventListener('beforeunload', beforeUnload);
  const close = async position => {
    if (closed) return true;
    if (closing) return false;
    closing = true;
    dialog.inert = true;
    if (bridge && !await bridge.flush()) { closing = false; dialog.inert = false; setFullscreen(true); return false; }
    closed = true;
    cancelAnimationFrame(layoutTick);
    document.removeEventListener('keydown', escape, true);
    window.removeEventListener('beforeunload', beforeUnload);
    position ||= bridge?.captureAnchor() || anchor;
    root.unmount(); dialog.close(); dialog.remove(); previousFocus?.focus(); onClose?.(position);
    return true;
  };
  const toggle = () => container ? setFullscreen(!fullscreen) : close();
  dialog.addEventListener('cancel', event => { event.preventDefault(); toggle(); });
  if (container) {dialog.show(); layout();} else dialog.showModal();
  root.render(<Reader paper={paper} principal={principal} operations={readerOperations(principal, toolClient)} chat={chat} anchor={anchor} close={toggle} control={value => { bridge = value; bridge.setFullscreen(fullscreen); }}
    isFullscreen={() => fullscreen} enterFullscreen={() => setFullscreen(true)}
    isCurrent={() => !closed && isCurrent()}
    frameReady={value => { sourceWindow = value; }}
    readingReady={value => { if (!closed && !closing) onReady?.({...value, instanceId}); }} />);
  return {close, setFullscreen, paperId: paper.id, principal, pdfUrl: paper.pdf_url, instanceId, get sourceWindow() { return sourceWindow; }};
}
