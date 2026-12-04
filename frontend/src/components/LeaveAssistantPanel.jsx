import { useState, useEffect, useRef } from 'react';
import api, { getErrorMessage } from '../utils/api';
import toast from 'react-hot-toast';
import {
  Bot, Send, X, Minimize2, Sparkles, Calendar, AlertTriangle, CheckCircle2,
  FileText, Shield, Settings, Upload, Play, History, Plus, RefreshCw, Mail, LogOut
} from 'lucide-react';

const SCOPE_LABELS = {
  own: 'Own Records Only',
  team: 'Team Read + Own Create',
  branch: 'Branch Read + Own Create',
  all: 'HR All-Access (AI Read & Create Only)',
};

export default function LeaveAssistantPanel({
  isFullscreen = false,
  standaloneApp = false,
  onClose = null,
  onLogout = null,
}) {
  const [activeTab, setActiveTab] = useState('chat'); // 'chat' | 'admin'
  const [config, setConfig] = useState(null);
  const [loadingCfg, setLoadingCfg] = useState(true);

  // Chat state
  const [sessions, setSessions] = useState([]);
  const [showSessions, setShowSessions] = useState(false);
  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);

  // Regularization nudges
  const [nudges, setNudges] = useState([]);
  const [regLeaveCode, setRegLeaveCode] = useState('CL');
  const [regReason, setRegReason] = useState('');
  const [submittingId, setSubmittingId] = useState(null);

  // Admin state
  const [adminSettings, setAdminSettings] = useState(null);
  const [policies, setPolicies] = useState([]);
  const [audits, setAudits] = useState([]);
  const [policyForm, setPolicyForm] = useState({
    title: 'Leave & Attendance Policy',
    version: '1.0',
    effective_date: new Date().toISOString().slice(0, 10),
    raw_text: '',
    activate: true,
  });
  const [policyFile, setPolicyFile] = useState(null);
  const [sandboxMsg, setSandboxMsg] = useState('');
  const [sandboxReply, setSandboxReply] = useState(null);
  const [runningJob, setRunningJob] = useState(false);

  const chatEndRef = useRef(null);

  useEffect(() => {
    loadInitial();
  }, []);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, sending]);

  async function loadInitial() {
    setLoadingCfg(true);
    try {
      const [cfgRes, regRes, sessRes] = await Promise.all([
        api.get('/hr/leave-assistant/config'),
        api.get('/hr/leave-assistant/regularizations').catch(() => ({ data: [] })),
        api.get('/hr/leave-assistant/sessions').catch(() => ({ data: [] })),
      ]);
      setConfig(cfgRes.data);
      setNudges(regRes.data || []);
      setSessions(sessRes.data || []);

      if (cfgRes.data?.is_hr_admin) {
        loadAdminData();
      }
    } catch (err) {
      toast.error(getErrorMessage(err, 'Failed to load Leave Assistant'));
    } finally {
      setLoadingCfg(false);
    }
  }

  async function loadAdminData() {
    try {
      const [st, pol, aud] = await Promise.all([
        api.get('/hr/leave-assistant/settings'),
        api.get('/hr/leave-assistant/policies'),
        api.get('/hr/leave-assistant/audit?limit=40'),
      ]);
      setAdminSettings(st.data);
      setPolicies(pol.data || []);
      setAudits(aud.data || []);
    } catch {
      // Non-admin or disabled
    }
  }

  async function openSession(sid) {
    try {
      const res = await api.get(`/hr/leave-assistant/sessions/${sid}`);
      setSessionId(sid);
      setMessages(res.data.messages || []);
      setShowSessions(false);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Could not load session'));
    }
  }

  function startNewChat() {
    setSessionId(null);
    setMessages([]);
    setShowSessions(false);
  }

  async function sendMessage(textOverride = null) {
    const text = (textOverride ?? input).trim();
    if (!text || sending) return;
    if (!textOverride) setInput('');

    const optimisticMsg = {
      id: `tmp-${Date.now()}`,
      role: 'user',
      content: text,
      structured_payload: null,
    };
    setMessages((prev) => [...prev, optimisticMsg]);
    setSending(true);

    try {
      const res = await api.post('/hr/leave-assistant/chat', {
        session_id: sessionId,
        message: text,
      });
      if (res.data.session_id && !sessionId) {
        setSessionId(res.data.session_id);
        api.get('/hr/leave-assistant/sessions').then((r) => setSessions(r.data || [])).catch(() => {});
      }
      setMessages((prev) => [
        ...prev,
        {
          id: `ast-${Date.now()}`,
          role: 'assistant',
          content: res.data.reply,
          structured_payload: {
            cards: res.data.cards || [],
            citations: res.data.citations || [],
          },
        },
      ]);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Assistant request failed'));
    } finally {
      setSending(false);
    }
  }

  async function handlePreviewFromNudge(nudge, leaveCode) {
    if (!nudge.absent_dates?.length) return;
    const sorted = [...nudge.absent_dates].sort();
    try {
      const res = await api.post('/hr/leave-assistant/preview', {
        leave_type_code: leaveCode,
        from_date: sorted[0],
        to_date: sorted[sorted.length - 1],
        is_half_day: false,
      });
      setMessages((prev) => [
        ...prev,
        {
          id: `prev-${Date.now()}`,
          role: 'assistant',
          content: `Preview generated for ${sorted[0]} to ${sorted[sorted.length - 1]} (${leaveCode}) to regularize your absent days:`,
          structured_payload: {
            cards: [
              {
                type: 'preview_card',
                preview_audit_id: res.data.preview_audit_id,
                idempotency_key: res.data.idempotency_key,
                can_submit: res.data.can_submit,
                preview: res.data.preview,
                nudge_id: nudge.id,
              },
            ],
            citations: [],
          },
        },
      ]);
      toast.success('Preview ready below');
    } catch (err) {
      toast.error(getErrorMessage(err, 'Preview failed'));
    }
  }

  async function handleConfirmAction(card, action, extra = {}) {
    const key = card.idempotency_key || `${action}-${Date.now()}`;
    setSubmittingId(key);
    try {
      const res = await api.post('/hr/leave-assistant/confirm', {
        action,
        idempotency_key: key,
        preview_audit_id: card.preview_audit_id || null,
        session_id: sessionId,
        reason: regReason || extra.reason || undefined,
        onduty_date: extra.onduty_date || undefined,
        nudge_id: card.nudge_id || extra.nudge_id || undefined,
      });

      if (action === 'cancel') {
        toast('Preview cancelled');
        return;
      }

      if (action === 'flag_biometric') {
        toast.success('Flagged for HR review');
        setNudges((prev) => prev.filter((n) => n.id !== extra.nudge_id));
        return;
      }

      toast.success('Request submitted!');
      setMessages((prev) => [
        ...prev,
        {
          id: `sub-${Date.now()}`,
          role: 'assistant',
          content: `Request submitted (${res.data.result?.reference || ''}).`,
          structured_payload: {
            cards: [{ type: 'submitted_card', result: res.data.result }],
            citations: [],
          },
        },
      ]);
      const regRes = await api.get('/hr/leave-assistant/regularizations').catch(() => ({ data: [] }));
      setNudges(regRes.data || []);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Submission failed'));
    } finally {
      setSubmittingId(null);
    }
  }

  async function saveSettings(e) {
    e.preventDefault();
    try {
      await api.post('/hr/leave-assistant/settings', adminSettings);
      toast.success('Assistant settings saved');
      loadInitial();
    } catch (err) {
      toast.error(getErrorMessage(err, 'Failed to save settings'));
    }
  }

  async function uploadPolicy(e) {
    e.preventDefault();
    try {
      const fd = new FormData();
      fd.append('title', policyForm.title);
      fd.append('version', policyForm.version);
      fd.append('effective_date', policyForm.effective_date);
      fd.append('activate', String(policyForm.activate));
      if (policyForm.raw_text) fd.append('raw_text', policyForm.raw_text);
      if (policyFile) fd.append('file', policyFile);
      await api.post('/hr/leave-assistant/policies', fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      toast.success('Policy uploaded');
      setPolicyFile(null);
      setPolicyForm((p) => ({ ...p, raw_text: '' }));
      loadAdminData();
    } catch (err) {
      toast.error(getErrorMessage(err, 'Policy upload failed'));
    }
  }

  async function activatePolicyVersion(id) {
    try {
      await api.post(`/hr/leave-assistant/policies/${id}/activate`);
      toast.success('Policy version activated');
      loadAdminData();
    } catch (err) {
      toast.error(getErrorMessage(err, 'Activation failed'));
    }
  }

  async function runSandboxTest() {
    if (!sandboxMsg.trim()) return;
    try {
      const res = await api.post('/hr/leave-assistant/admin/test-prompt', { message: sandboxMsg });
      setSandboxReply(res.data);
    } catch (err) {
      toast.error(getErrorMessage(err, 'Sandbox test failed'));
    }
  }

  async function triggerJob(endpoint, label) {
    setRunningJob(true);
    try {
      const res = await api.post(endpoint, {});
      toast.success(`${label} completed`);
      loadAdminData();
      if (endpoint.includes('month-end')) {
        toast(`Drafts: ${res.data.draft_count} | Email: ${res.data.email_status}`, { duration: 5000 });
      } else {
        toast(`Scanned: ${res.data.employees_scanned} | Nudges: ${res.data.nudges_created}`, { duration: 5000 });
      }
    } catch (err) {
      toast.error(getErrorMessage(err, `${label} failed`));
    } finally {
      setRunningJob(false);
    }
  }

  if (loadingCfg) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', padding: 40, color: 'var(--text2)' }}>
        <RefreshCw size={18} style={{ animation: 'spin 1s linear infinite', marginRight: 8 }} />
        Loading Leave Assistant...
      </div>
    );
  }

  const ownNudges = nudges.filter((n) => n.is_own);
  const teamNudges = nudges.filter((n) => !n.is_own);

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: isFullscreen ? '100dvh' : 'calc(100dvh - 90px)',
        background: 'var(--bg)',
        color: 'var(--text)',
        overflow: 'hidden',
      }}
    >
      {/* Top Bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '10px 14px',
          borderBottom: '1px solid var(--border)',
          background: 'var(--bg2)',
          gap: 8,
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div
            style={{
              width: 34,
              height: 34,
              borderRadius: 10,
              background: 'var(--accent)',
              color: '#fff',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              flexShrink: 0,
            }}
          >
            <Bot size={18} />
          </div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 15, display: 'flex', alignItems: 'center', gap: 6 }}>
              Leave & Regularization AI
              {!config?.can_create && (
                <span style={{ fontSize: 11, padding: '2px 7px', borderRadius: 99, background: 'var(--bg3)', color: 'var(--text2)' }}>
                  Read-Only
                </span>
              )}
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text2)', display: 'flex', alignItems: 'center', gap: 6 }}>
              <Shield size={11} />
              {SCOPE_LABELS[config?.scope] || 'Own Records'}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          {config?.is_hr_admin && (
            <>
              <button
                onClick={() => setActiveTab('chat')}
                style={{
                  padding: '6px 12px',
                  borderRadius: 8,
                  border: '1px solid var(--border)',
                  background: activeTab === 'chat' ? 'var(--accent)' : 'var(--bg)',
                  color: activeTab === 'chat' ? '#fff' : 'var(--text)',
                  fontSize: 12.5,
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                Assistant
              </button>
              <button
                onClick={() => setActiveTab('admin')}
                style={{
                  padding: '6px 12px',
                  borderRadius: 8,
                  border: '1px solid var(--border)',
                  background: activeTab === 'admin' ? 'var(--accent)' : 'var(--bg)',
                  color: activeTab === 'admin' ? '#fff' : 'var(--text)',
                  fontSize: 12.5,
                  fontWeight: 600,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 4,
                }}
              >
                <Settings size={13} /> Admin & Policies
              </button>
            </>
          )}

          {activeTab === 'chat' && (
            <>
              <button
                onClick={() => setShowSessions((s) => !s)}
                title="Past Conversations"
                style={{
                  padding: '6px 10px',
                  borderRadius: 8,
                  border: '1px solid var(--border)',
                  background: 'var(--bg)',
                  color: 'var(--text)',
                  fontSize: 12,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 4,
                }}
              >
                <History size={14} />
              </button>
              <button
                onClick={startNewChat}
                title="New Chat"
                style={{
                  padding: '6px 10px',
                  borderRadius: 8,
                  border: '1px solid var(--border)',
                  background: 'var(--bg)',
                  color: 'var(--text)',
                  fontSize: 12,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 4,
                }}
              >
                <Plus size={14} /> New
              </button>
            </>
          )}

          {standaloneApp && onLogout && (
            <button
              onClick={onLogout}
              title="Logout"
              style={{
                padding: '6px 10px',
                borderRadius: 8,
                border: '1px solid var(--border)',
                background: 'var(--bg)',
                color: '#dc2626',
                cursor: 'pointer',
              }}
            >
              <LogOut size={15} />
            </button>
          )}

          {onClose && (
            <button
              onClick={onClose}
              title="Minimize"
              style={{
                padding: '6px 10px',
                borderRadius: 8,
                border: '1px solid var(--border)',
                background: 'var(--bg)',
                color: 'var(--text)',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
              }}
            >
              {isFullscreen ? <Minimize2 size={16} /> : <X size={16} />}
            </button>
          )}
        </div>
      </div>

      {/* Main Content */}
      {activeTab === 'chat' ? (
        <div style={{ display: 'flex', flex: 1, minHeight: 0, position: 'relative' }}>
          {/* Sessions Drawer */}
          {showSessions && (
            <div
              style={{
                width: 260,
                maxWidth: '80vw',
                borderRight: '1px solid var(--border)',
                background: 'var(--bg2)',
                overflowY: 'auto',
                padding: 10,
                position: isFullscreen ? 'absolute' : 'relative',
                top: 0,
                bottom: 0,
                left: 0,
                zIndex: 20,
              }}
            >
              <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text2)', marginBottom: 8 }}>
                Recent Chats
              </div>
              {sessions.length === 0 && (
                <div style={{ fontSize: 12, color: 'var(--text2)' }}>No saved conversations yet.</div>
              )}
              {sessions.map((s) => (
                <button
                  key={s.id}
                  onClick={() => openSession(s.id)}
                  style={{
                    width: '100%',
                    textAlign: 'left',
                    padding: '8px 10px',
                    borderRadius: 8,
                    border: 'none',
                    marginBottom: 4,
                    cursor: 'pointer',
                    background: s.id === sessionId ? 'var(--accent)' : 'transparent',
                    color: s.id === sessionId ? '#fff' : 'var(--text)',
                    fontSize: 12.5,
                  }}
                >
                  <div style={{ fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {s.title || 'Leave Chat'}
                  </div>
                </button>
              ))}
            </div>
          )}

          {/* Chat Column */}
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}>
            <div style={{ flex: 1, overflowY: 'auto', padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 12 }}>
              {/* Static HR Contact Banner if disabled */}
              {config && !config.enabled && (
                <div style={{ padding: 12, borderRadius: 10, background: '#fef3c7', color: '#92400e', fontSize: 13 }}>
                  <strong>Leave Assistant is disabled.</strong> {config.hr_contact_note}{' '}
                  <a href={`mailto:${config.hr_contact_email}`} style={{ fontWeight: 700, color: '#92400e' }}>
                    {config.hr_contact_email}
                  </a>
                </div>
              )}

              {/* Pending 10-Day Regularization Cards */}
              {ownNudges.map((n) => (
                <div
                  key={n.id}
                  style={{
                    padding: 14,
                    borderRadius: 12,
                    border: '1px solid #f59e0b',
                    background: 'var(--bg2)',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, fontSize: 13.5, color: '#b45309', marginBottom: 6 }}>
                    <AlertTriangle size={16} />
                    Absent Regularization Needed ({n.period_key})
                  </div>
                  <div style={{ fontSize: 13, marginBottom: 8 }}>
                    Unregularized absent date(s): <strong>{n.absent_dates.join(', ')}</strong>
                  </div>
                  <div style={{ fontSize: 12.5, color: 'var(--text2)', marginBottom: 10 }}>
                    Available paid balances:{' '}
                    {Object.entries(n.suggested_balances || {}).map(([k, v]) => `${k}: ${v}d`).join(' | ') || 'None'}
                  </div>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                    <select
                      value={regLeaveCode}
                      onChange={(e) => setRegLeaveCode(e.target.value)}
                      style={{ padding: '6px 10px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 12.5 }}
                    >
                      {(config?.leave_types || []).map((lt) => (
                        <option key={lt.code} value={lt.code}>{lt.code} - {lt.name}</option>
                      ))}
                    </select>
                    <button
                      onClick={() => handlePreviewFromNudge(n, regLeaveCode)}
                      style={{ padding: '7px 12px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}
                    >
                      Preview Leave to Avoid LOP
                    </button>
                    {n.absent_dates.length === 1 && config?.submit_enabled && (
                      <button
                        onClick={() =>
                          handleConfirmAction(
                            { idempotency_key: `od-${n.id}-${Date.now()}`, nudge_id: n.id },
                            'confirm_onduty',
                            { onduty_date: n.absent_dates[0], reason: 'Regularized via Assistant' }
                          )
                        }
                        style={{ padding: '7px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}
                      >
                        Apply On-Duty
                      </button>
                    )}
                    <button
                      onClick={() =>
                        handleConfirmAction(
                          { idempotency_key: `bio-${n.id}-${Date.now()}` },
                          'flag_biometric',
                          { nudge_id: n.id, reason: `Missed punch on ${n.absent_dates.join(', ')}` }
                        )
                      }
                      style={{ padding: '7px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: '#b45309', fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}
                    >
                      Flag Biometric Miss to HR
                    </button>
                  </div>
                </div>
              ))}

              {/* Manager / HR Team Regularization Summary */}
              {teamNudges.length > 0 && (
                <div style={{ padding: 12, borderRadius: 10, border: '1px solid var(--border)', background: 'var(--bg2)', fontSize: 12.5 }}>
                  <strong>Team / Org Pending Regularizations ({teamNudges.length}):</strong>{' '}
                  {teamNudges.slice(0, 5).map((tn) => `${tn.employee_name} (${tn.absent_dates.join(', ')})`).join(' · ')}
                </div>
              )}

              {/* Welcome & Quick Chips */}
              {messages.length === 0 && (
                <div style={{ margin: 'auto', textAlign: 'center', maxWidth: 480, padding: '20px 10px' }}>
                  <Sparkles size={28} style={{ color: 'var(--accent)', marginBottom: 8 }} />
                  <h3 style={{ fontSize: 17, fontWeight: 700, marginBottom: 6 }}>
                    How can I help with your leave today?
                  </h3>
                  <p style={{ fontSize: 13, color: 'var(--text2)', marginBottom: 14 }}>
                    Check balances, ask leave policy rules, or preview a leave request before submitting to your Line Manager.
                  </p>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'center' }}>
                    {[
                      'What is my leave balance?',
                      'Explain the sandwich leave policy',
                      'Check my pending leave requests',
                      'Apply leave for tomorrow',
                    ].map((q) => (
                      <button
                        key={q}
                        onClick={() => sendMessage(q)}
                        style={{
                          padding: '7px 12px',
                          borderRadius: 99,
                          border: '1px solid var(--border)',
                          background: 'var(--bg2)',
                          color: 'var(--text)',
                          fontSize: 12.5,
                          cursor: 'pointer',
                        }}
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {/* Message Stream */}
              {messages.map((m) => (
                <div
                  key={m.id}
                  style={{
                    alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                    maxWidth: '88%',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div
                    style={{
                      padding: '10px 14px',
                      borderRadius: m.role === 'user' ? '14px 14px 4px 14px' : '14px 14px 14px 4px',
                      background: m.role === 'user' ? 'var(--accent)' : 'var(--bg2)',
                      color: m.role === 'user' ? '#fff' : 'var(--text)',
                      border: m.role === 'user' ? 'none' : '1px solid var(--border)',
                      fontSize: 13.5,
                      lineHeight: 1.5,
                      whiteSpace: 'pre-wrap',
                    }}
                  >
                    {m.content}
                  </div>

                  {/* Policy Citations */}
                  {m.structured_payload?.citations?.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      {m.structured_payload.citations.map((c, idx) => (
                        <span
                          key={idx}
                          style={{
                            fontSize: 11,
                            padding: '3px 8px',
                            borderRadius: 99,
                            background: 'var(--bg2)',
                            border: '1px solid var(--border)',
                            color: 'var(--text2)',
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: 4,
                          }}
                        >
                          <FileText size={11} /> {c.title} v{c.version} · {c.section_ref}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Interactive Cards */}
                  {(m.structured_payload?.cards || []).map((card, idx) => {
                    if (card.type === 'preview_card' && card.preview) {
                      const p = card.preview;
                      return (
                        <div
                          key={idx}
                          style={{
                            padding: 14,
                            borderRadius: 12,
                            background: 'var(--bg2)',
                            border: '1px solid var(--accent)',
                            fontSize: 13,
                          }}
                        >
                          <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 6 }}>
                            <Calendar size={15} /> Leave Preview ({p.leave_type_code} — {p.leave_type_name})
                          </div>
                          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8, marginBottom: 8 }}>
                            <div><strong>Dates:</strong> {p.from_date} to {p.to_date}</div>
                            <div><strong>Working Days:</strong> {p.requested_working_days}</div>
                            <div><strong>Paid Deducted:</strong> {p.paid_days_deducted}d</div>
                            <div><strong>Expected LOP:</strong> {p.total_expected_lop_days}d</div>
                            <div><strong>Approver:</strong> {p.approver_name}</div>
                            {p.sandwich_dates?.length > 0 && (
                              <div style={{ color: '#b45309' }}>
                                <strong>Sandwich Days:</strong> {p.sandwich_dates.join(', ')}
                              </div>
                            )}
                          </div>
                          {p.warnings?.length > 0 && (
                            <div style={{ padding: 8, borderRadius: 8, background: '#fef3c7', color: '#92400e', fontSize: 12, marginBottom: 10 }}>
                              {p.warnings.map((w, wi) => <div key={wi}>• {w}</div>)}
                            </div>
                          )}
                          {card.can_submit && p.eligible && (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                              <input
                                type="text"
                                placeholder="Reason (optional)"
                                value={regReason}
                                onChange={(e) => setRegReason(e.target.value)}
                                style={{ padding: '7px 10px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 12.5 }}
                              />
                              <div style={{ display: 'flex', gap: 8 }}>
                                <button
                                  disabled={submittingId === card.idempotency_key}
                                  onClick={() => handleConfirmAction(card, 'confirm_leave')}
                                  style={{ padding: '8px 14px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontWeight: 700, fontSize: 12.5, cursor: 'pointer' }}
                                >
                                  {submittingId === card.idempotency_key ? 'Submitting...' : 'Confirm & Submit'}
                                </button>
                                <button
                                  onClick={() => handleConfirmAction(card, 'cancel')}
                                  style={{ padding: '8px 14px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 12.5, cursor: 'pointer' }}
                                >
                                  Cancel
                                </button>
                              </div>
                            </div>
                          )}
                          {!config?.submit_enabled && (
                            <div style={{ fontSize: 12, color: 'var(--text2)', marginTop: 4 }}>
                              Preview-only mode is active. Submission via assistant is disabled by HR.
                            </div>
                          )}
                        </div>
                      );
                    }

                    if (card.type === 'submitted_card' && card.result) {
                      const r = card.result;
                      return (
                        <div
                          key={idx}
                          style={{
                            padding: 12,
                            borderRadius: 12,
                            background: '#dcfce7',
                            color: '#166534',
                            border: '1px solid #86efac',
                            fontSize: 13,
                          }}
                        >
                          <div style={{ fontWeight: 700, display: 'flex', alignItems: 'center', gap: 6 }}>
                            <CheckCircle2 size={16} /> Submitted: {r.reference} ({r.status})
                          </div>
                          <div>
                            Dates: {r.from_date || r.date} {r.to_date ? `to ${r.to_date}` : ''} · Approver: {r.approver_name || 'Line Manager'}
                          </div>
                        </div>
                      );
                    }
                    return null;
                  })}
                </div>
              ))}

              {sending && (
                <div style={{ alignSelf: 'flex-start', padding: '10px 14px', borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)', fontSize: 13, color: 'var(--text2)' }}>
                  Thinking...
                </div>
              )}
              <div ref={chatEndRef} />
            </div>

            {/* Sticky Composer */}
            <div
              style={{
                padding: '10px 14px',
                paddingBottom: 'max(10px, env(safe-area-inset-bottom))',
                borderTop: '1px solid var(--border)',
                background: 'var(--bg2)',
                display: 'flex',
                alignItems: 'center',
                gap: 8,
              }}
            >
              <input
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && sendMessage()}
                placeholder="Ask about leave balance, policy, or apply leave..."
                style={{
                  flex: 1,
                  padding: '10px 14px',
                  borderRadius: 99,
                  border: '1px solid var(--border)',
                  background: 'var(--bg)',
                  color: 'var(--text)',
                  fontSize: 14,
                  outline: 'none',
                }}
              />
              <button
                onClick={() => sendMessage()}
                disabled={sending || !input.trim()}
                style={{
                  width: 40,
                  height: 40,
                  borderRadius: '50%',
                  border: 'none',
                  background: 'var(--accent)',
                  color: '#fff',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  cursor: 'pointer',
                  opacity: sending || !input.trim() ? 0.5 : 1,
                  flexShrink: 0,
                }}
              >
                <Send size={17} />
              </button>
            </div>
          </div>
        </div>
      ) : (
        /* HR Admin & Policies Tab */
        <div style={{ flex: 1, overflowY: 'auto', padding: 16, display: 'flex', flexDirection: 'column', gap: 18 }}>
          {/* Quick Automation Triggers */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <button
              disabled={runningJob}
              onClick={() => triggerJob('/hr/leave-assistant/regularizations/run-scan', '10-Day Absent Scan')}
              style={{ padding: '9px 14px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontWeight: 600, fontSize: 13, cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6 }}
            >
              <Play size={14} /> Run 10-Day Absent Scan Now
            </button>
            <button
              disabled={runningJob}
              onClick={() => triggerJob('/hr/leave-assistant/month-end/run-draft-payroll', 'Month-End Draft Payroll')}
              style={{ padding: '9px 14px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg2)', color: 'var(--text)', fontWeight: 600, fontSize: 13, cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6 }}
            >
              <Mail size={14} /> Run Month-End Draft & Email HR
            </button>
          </div>

          {/* Settings & AI Playbook */}
          {adminSettings && (
            <form onSubmit={saveSettings} style={{ padding: 14, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ fontWeight: 700, fontSize: 14 }}>Rollout Flags, AI Behavior Playbook & Automation</div>
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 13 }}>
                <label><input type="checkbox" checked={!!adminSettings.leave_assistant_enabled} onChange={(e) => setAdminSettings({ ...adminSettings, leave_assistant_enabled: e.target.checked })} /> Assistant Enabled</label>
                <label><input type="checkbox" checked={!!adminSettings.leave_assistant_preview_enabled} onChange={(e) => setAdminSettings({ ...adminSettings, leave_assistant_preview_enabled: e.target.checked })} /> Preview Enabled</label>
                <label><input type="checkbox" checked={!!adminSettings.leave_assistant_submit_enabled} onChange={(e) => setAdminSettings({ ...adminSettings, leave_assistant_submit_enabled: e.target.checked })} /> Submission Enabled</label>
                <label><input type="checkbox" checked={!!adminSettings.ten_day_regularization_enabled} onChange={(e) => setAdminSettings({ ...adminSettings, ten_day_regularization_enabled: e.target.checked })} /> 10-Day Auto Scan</label>
                <label><input type="checkbox" checked={!!adminSettings.auto_month_end_draft_payroll} onChange={(e) => setAdminSettings({ ...adminSettings, auto_month_end_draft_payroll: e.target.checked })} /> Month-End Auto Draft Payroll</label>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                <div>
                  <label style={{ fontSize: 12, color: 'var(--text2)' }}>HR Payroll Report Emails (comma-separated)</label>
                  <input
                    type="text"
                    value={adminSettings.hr_payroll_report_emails || ''}
                    onChange={(e) => setAdminSettings({ ...adminSettings, hr_payroll_report_emails: e.target.value })}
                    style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
                  />
                </div>
                <div>
                  <label style={{ fontSize: 12, color: 'var(--text2)' }}>Static HR Contact Email</label>
                  <input
                    type="text"
                    value={adminSettings.hr_contact_email || ''}
                    onChange={(e) => setAdminSettings({ ...adminSettings, hr_contact_email: e.target.value })}
                    style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
                  />
                </div>
              </div>
              <div>
                <label style={{ fontSize: 12, color: 'var(--text2)' }}>AI Guidance & Behavior Playbook (Custom Instructions)</label>
                <textarea
                  rows={4}
                  placeholder="e.g. Always suggest Casual Leave (CL) before Privilege Leave (PL)..."
                  value={adminSettings.leave_assistant_instructions || ''}
                  onChange={(e) => setAdminSettings({ ...adminSettings, leave_assistant_instructions: e.target.value })}
                  style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 13 }}
                />
              </div>
              <button type="submit" style={{ alignSelf: 'flex-start', padding: '8px 16px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontWeight: 600, cursor: 'pointer' }}>
                Save Settings
              </button>
            </form>
          )}

          {/* Sandbox Prompt Test */}
          <div style={{ padding: 14, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)' }}>
            <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 8 }}>Test Prompt Sandbox (Dry Run)</div>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                type="text"
                placeholder="Test a sample question..."
                value={sandboxMsg}
                onChange={(e) => setSandboxMsg(e.target.value)}
                style={{ flex: 1, padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
              />
              <button onClick={runSandboxTest} style={{ padding: '8px 14px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontWeight: 600, cursor: 'pointer' }}>
                Test
              </button>
            </div>
            {sandboxReply && (
              <div style={{ marginTop: 10, padding: 10, borderRadius: 8, background: 'var(--bg)', fontSize: 13 }}>
                {sandboxReply.reply}
              </div>
            )}
          </div>

          {/* Policy Upload & Versions */}
          <form onSubmit={uploadPolicy} style={{ padding: 14, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ fontWeight: 700, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
              <Upload size={15} /> Upload Leave Policy (PDF or Markdown/Text)
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 8 }}>
              <input type="text" required placeholder="Policy Title" value={policyForm.title} onChange={(e) => setPolicyForm({ ...policyForm, title: e.target.value })} style={{ padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }} />
              <input type="text" required placeholder="Version (e.g. 2.0)" value={policyForm.version} onChange={(e) => setPolicyForm({ ...policyForm, version: e.target.value })} style={{ padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }} />
              <input type="date" required value={policyForm.effective_date} onChange={(e) => setPolicyForm({ ...policyForm, effective_date: e.target.value })} style={{ padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }} />
              <input type="file" accept=".pdf,.md,.txt" onChange={(e) => setPolicyFile(e.target.files?.[0] || null)} />
            </div>
            <textarea
              rows={3}
              placeholder="Or paste policy Markdown/text directly..."
              value={policyForm.raw_text}
              onChange={(e) => setPolicyForm({ ...policyForm, raw_text: e.target.value })}
              style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)', fontSize: 13 }}
            />
            <button type="submit" style={{ alignSelf: 'flex-start', padding: '8px 16px', borderRadius: 8, border: 'none', background: 'var(--accent)', color: '#fff', fontWeight: 600, cursor: 'pointer' }}>
              Upload & Index Policy
            </button>

            <div style={{ marginTop: 8 }}>
              {policies.map((p) => (
                <div key={p.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 0', borderTop: '1px solid var(--border)', fontSize: 13 }}>
                  <div>
                    <strong>{p.title}</strong> v{p.version} (Effective: {p.effective_date}, {p.chunk_count} sections)
                    {p.is_active && <span style={{ marginLeft: 8, color: '#16a34a', fontWeight: 700 }}>ACTIVE</span>}
                  </div>
                  {!p.is_active && (
                    <button type="button" onClick={() => activatePolicyVersion(p.id)} style={{ padding: '4px 10px', borderRadius: 6, border: '1px solid var(--border)', background: 'var(--bg)', cursor: 'pointer', fontSize: 12 }}>
                      Activate
                    </button>
                  )}
                </div>
              ))}
            </div>
          </form>

          {/* Audit Log */}
          <div style={{ padding: 14, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)' }}>
            <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 8 }}>Assistant Audit Log (Latest 40)</div>
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                <thead>
                  <tr style={{ textAlign: 'left', borderBottom: '1px solid var(--border)' }}>
                    <th style={{ padding: 6 }}>Time</th>
                    <th style={{ padding: 6 }}>Action</th>
                    <th style={{ padding: 6 }}>Emp ID</th>
                    <th style={{ padding: 6 }}>Policy</th>
                    <th style={{ padding: 6 }}>Status</th>
                    <th style={{ padding: 6 }}>Req ID</th>
                  </tr>
                </thead>
                <tbody>
                  {audits.map((a) => (
                    <tr key={a.id} style={{ borderBottom: '1px solid var(--border)' }}>
                      <td style={{ padding: 6 }}>{a.created_at?.slice(0, 19).replace('T', ' ')}</td>
                      <td style={{ padding: 6 }}>{a.action_type}</td>
                      <td style={{ padding: 6 }}>{a.employee_id || '-'}</td>
                      <td style={{ padding: 6 }}>{a.policy_version || '-'}</td>
                      <td style={{ padding: 6 }}>{a.confirmation_status || '-'}</td>
                      <td style={{ padding: 6 }}>{a.leave_request_id || a.onduty_request_id || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
