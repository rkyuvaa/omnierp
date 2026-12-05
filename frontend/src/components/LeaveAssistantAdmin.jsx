import { useState, useEffect } from 'react';
import api, { getErrorMessage } from '../utils/api';
import toast from 'react-hot-toast';
import { Upload, Play, Mail, KeyRound, CheckCircle2 } from 'lucide-react';

export default function LeaveAssistantAdmin({ onSettingsSaved = null }) {
  const [adminSettings, setAdminSettings] = useState(null);
  const [geminiKeyInput, setGeminiKeyInput] = useState('');
  const [llmKeyInput, setLlmKeyInput] = useState('');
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

  useEffect(() => {
    loadAdminData();
  }, []);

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
    } catch (err) {
      toast.error(getErrorMessage(err, 'Failed to load Leave AI settings'));
    }
  }

  async function saveSettings(e) {
    e.preventDefault();
    try {
      const payload = { ...adminSettings };
      if (geminiKeyInput.trim()) payload.gemini_api_key = geminiKeyInput.trim();
      if (llmKeyInput.trim()) payload.llm_api_key = llmKeyInput.trim();
      await api.post('/hr/leave-assistant/settings', payload);
      toast.success('Leave AI settings saved');
      setGeminiKeyInput('');
      setLlmKeyInput('');
      await loadAdminData();
      onSettingsSaved?.();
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
      toast.success('Policy uploaded & indexed');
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

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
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

      {/* Settings, API Key & AI Playbook */}
      {adminSettings && (
        <form onSubmit={saveSettings} style={{ padding: 14, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ fontWeight: 700, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
            <KeyRound size={15} /> AI Provider, API Key, Rollout Flags & Automation
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10 }}>
            <div>
              <label style={{ fontSize: 12, color: 'var(--text2)' }}>AI Provider</label>
              <select
                value={adminSettings.llm_provider || 'gemini'}
                onChange={(e) => setAdminSettings({ ...adminSettings, llm_provider: e.target.value })}
                style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
              >
                <option value="gemini">Google Gemini (Recommended)</option>
                <option value="openai">OpenAI / Ollama Compatible</option>
              </select>
            </div>
            <div>
              <label style={{ fontSize: 12, color: 'var(--text2)' }}>AI Model</label>
              <input
                type="text"
                value={adminSettings.llm_model || ''}
                placeholder="gemini-2.5-flash"
                onChange={(e) => setAdminSettings({ ...adminSettings, llm_model: e.target.value })}
                style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
              />
            </div>
            {adminSettings.llm_provider === 'gemini' ? (
              <div>
                <label style={{ fontSize: 12, color: 'var(--text2)', display: 'flex', alignItems: 'center', gap: 6 }}>
                  Gemini API Key
                  {adminSettings.has_gemini_api_key && (
                    <span style={{ color: '#16a34a', fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 2 }}>
                      <CheckCircle2 size={11} /> Saved
                    </span>
                  )}
                </label>
                <input
                  type="password"
                  value={geminiKeyInput}
                  placeholder={adminSettings.has_gemini_api_key ? '•••••••• (leave blank to keep)' : 'AIza...'}
                  onChange={(e) => setGeminiKeyInput(e.target.value)}
                  style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
                />
              </div>
            ) : (
              <>
                <div>
                  <label style={{ fontSize: 12, color: 'var(--text2)', display: 'flex', alignItems: 'center', gap: 6 }}>
                    OpenAI / LLM API Key
                    {adminSettings.has_llm_api_key && (
                      <span style={{ color: '#16a34a', fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 2 }}>
                        <CheckCircle2 size={11} /> Saved
                      </span>
                    )}
                  </label>
                  <input
                    type="password"
                    value={llmKeyInput}
                    placeholder={adminSettings.has_llm_api_key ? '•••••••• (leave blank to keep)' : 'sk-...'}
                    onChange={(e) => setLlmKeyInput(e.target.value)}
                    style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
                  />
                </div>
                <div>
                  <label style={{ fontSize: 12, color: 'var(--text2)' }}>Custom Base URL (for Ollama/vLLM)</label>
                  <input
                    type="text"
                    value={adminSettings.llm_base_url || ''}
                    placeholder="http://host.docker.internal:11434/v1"
                    onChange={(e) => setAdminSettings({ ...adminSettings, llm_base_url: e.target.value })}
                    style={{ width: '100%', padding: 8, borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)' }}
                  />
                </div>
              </>
            )}
          </div>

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
                <th style={{ padding: 6 }}>Error / Details</th>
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
                  <td style={{ padding: 6, color: a.error_detail ? '#dc2626' : 'var(--text2)', maxWidth: 260, wordBreak: 'break-word' }}>{a.error_detail || '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
