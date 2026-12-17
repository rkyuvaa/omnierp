import { useState, useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import api from '../../utils/api';
import Layout from '../../components/Layout';
import toast from 'react-hot-toast';
import { CheckCircle, XCircle, Clock, User, Calendar, RotateCcw } from 'lucide-react';
import { useAuth } from '../../hooks/useAuth';
import { useConfirm } from '../../hooks/useConfirm';

export function formatLeaveDuration(req) {
  if (!req) return '';
  if (req.day_label) return req.day_label;
  const isHalf = req.is_half_day || Number(req.total_days) === 0.5;
  if (isHalf) {
    const s = (req.half_day_session || 'morning').toLowerCase();
    const sessionLabel = (s === 'afternoon' || s === 'second_half' || s === '2nd_half') ? 'Second Half' : 'First Half';
    return `0.5 day (${sessionLabel})`;
  }
  const days = Number(req.total_days || 1);
  return `${days} day${days > 1 ? 's' : ''} (Full Day)`;
}

export default function Approvals() {
  const { user } = useAuth();
  const { askConfirm, confirmModal } = useConfirm();
  const [searchParams] = useSearchParams();
  const [approvers, setApprovers] = useState([]);
  const [selectedApprover, setSelectedApprover] = useState('');
  const [pendingLeave, setPendingLeave] = useState([]);
  const [pendingPerm, setPendingPerm] = useState([]);
  const [pendingOD, setPendingOD] = useState([]);
  const [allLeave, setAllLeave] = useState([]);
  const [allPerm, setAllPerm] = useState([]);
  const [allOD, setAllOD] = useState([]);
  const [loading, setLoading] = useState(false);
  const [pendingLoaded, setPendingLoaded] = useState(false);
  const [tab, setTab] = useState('pending');
  const [sandwichLeaves, setSandwichLeaves] = useState([]);
  const [sandwichMonth, setSandwichMonth] = useState(new Date().getMonth() + 1);
  const [sandwichYear, setSandwichYear] = useState(new Date().getFullYear());
  const [sandwichReason, setSandwichReason] = useState({});
  const [bulkReason, setBulkReason] = useState('');
  const [bulkLoading, setBulkLoading] = useState(false);
  const [showProcessedSandwich, setShowProcessedSandwich] = useState(false);
  const [remarkModal, setRemarkModal] = useState(null);
  const [remark, setRemark] = useState('');
  const [action, setAction] = useState('');
  const [revokeModal, setRevokeModal] = useState(null);
  const [revokeRemark, setRevokeRemark] = useState('');
  const [changeTypeModal, setChangeTypeModal] = useState(null);
  const [changeTypeLeaveTypeId, setChangeTypeLeaveTypeId] = useState('');
  const [changeTypeRemark, setChangeTypeRemark] = useState('');
  const [leaveTypes, setLeaveTypes] = useState([]);

  useEffect(() => {
    api.get('/hr/employees/', { params: { is_active: true } }).then(r => {
      setApprovers(r.data);
      // Start with empty = All Employees
    });
  }, []);

  useEffect(() => {
    fetchData();
  }, [selectedApprover, tab, sandwichMonth, sandwichYear]);

  useEffect(() => {
    const refId = searchParams.get('id');
    const refType = searchParams.get('type'); // 'leave', 'permission', or 'onduty'
    if (refId && refType) {
      if (tab === 'pending' && pendingLoaded) {
        const isPendingLeave = pendingLeave.some(r => String(r.id) === String(refId));
        const isPendingPerm = pendingPerm.some(r => String(r.id) === String(refId));
        const isPendingOD = pendingOD.some(r => String(r.id) === String(refId));
        if (
          (refType === 'leave' && !isPendingLeave) ||
          (refType === 'permission' && !isPendingPerm) ||
          (refType === 'onduty' && !isPendingOD)
        ) {
          setTab('history');
        }
      }

      const domType = refType === 'onduty' ? 'od' : refType;
      setTimeout(() => {
        const element = document.getElementById(`${domType}-${refId}`);
        if (element) {
          element.scrollIntoView({ behavior: 'smooth', block: 'center' });
          element.style.outline = '2.5px solid var(--accent)';
          element.style.outlineOffset = '2px';
          element.style.transition = 'outline 0.3s ease';
          
          setTimeout(() => {
            element.style.outline = 'none';
          }, 3000);
        }
      }, 600);
    }
  }, [pendingLoaded, pendingLeave, pendingPerm, pendingOD, allLeave, allPerm, allOD, tab, searchParams]);

  async function fetchData() {
    setLoading(true);
    try {
      if (tab === 'pending') {
        const params = selectedApprover ? { approver_id: selectedApprover } : {};
        const [lv, pm, od] = await Promise.all([
          api.get('/hr/leave/pending', { params }),
          api.get('/hr/permission/pending', { params }),
          api.get('/hr/onduty/pending', { params }),
        ]);
        setPendingLeave(lv.data);
        setPendingPerm(pm.data);
        setPendingOD(od.data);
        setPendingLoaded(true);
      } else if (tab === 'history') {
        const [lv, pm, od] = await Promise.all([
          api.get('/hr/leave/all'),
          api.get('/hr/permission/all'),
          api.get('/hr/onduty/all'),
        ]);
        setAllLeave(lv.data.filter(r => r.status !== 'pending'));
        setAllPerm(pm.data.filter(r => r.status !== 'pending'));
        setAllOD(od.data.filter(r => r.status !== 'pending'));
      } else if (tab === 'sandwich') {
        const res = await api.get('/hr/attendance/sandwich-leaves', {
          params: { month: sandwichMonth, year: sandwichYear }
        });
        setSandwichLeaves(res.data);
      }
    } catch { toast.error('Failed to load'); }
    finally { setLoading(false); }
  }

  async function handleSandwichDecision(empId, dateStr, action) {
    try {
      const reason = sandwichReason[`${empId}-${dateStr}`] || '';
      await api.post('/hr/attendance/sandwich-decision', {
        employee_id: empId,
        date: dateStr,
        action,
        reason: reason || (action === 'deduct' ? 'Deducted as Sandwich LOP' : 'Ignored sandwich LOP')
      });
      toast.success(`Deduction successfully ${action === 'deduct' ? 'applied' : 'ignored'}`);
      fetchData();
    } catch {
      toast.error('Failed to apply decision');
    }
  }

  async function handleBulkSandwichDecision(action) {
    if (!(await askConfirm({
      title: 'Bulk Sandwich Decision',
      message: `Are you sure you want to bulk ${action === 'deduct' ? 'deduct LOP for' : 'ignore'} all ${sandwichLeaves.length} sandwich Sundays?`,
      confirmText: action === 'deduct' ? 'Deduct LOP' : 'Ignore All',
      variant: action === 'deduct' ? 'danger' : 'warning',
    }))) {
      return;
    }
    setBulkLoading(true);
    try {
      await Promise.all(sandwichLeaves.map(item => {
        const reason = bulkReason || (action === 'deduct' ? 'Deducted as Sandwich LOP' : 'Ignored sandwich LOP');
        return api.post('/hr/attendance/sandwich-decision', {
          employee_id: item.employee_id,
          date: item.date,
          action,
          reason
        });
      }));
      toast.success(`Successfully bulk ${action === 'deduct' ? 'deducted' : 'ignored'} all items.`);
      setBulkReason('');
      fetchData();
    } catch {
      toast.error('Failed to complete some bulk decisions');
      fetchData();
    } finally {
      setBulkLoading(false);
    }
  }

  function openAction(req, act, type) {
    setRemarkModal({ req, type });
    setAction(act);
    setRemark('');
  }

  async function doAction() {
    const { req, type } = remarkModal;
    try {
      const endpoint = type === 'leave'
        ? `/hr/leave/${req.id}/${action}`
        : type === 'permission'
        ? `/hr/permission/${req.id}/${action}`
        : `/hr/onduty/${req.id}/${action}`;
      await api.post(endpoint, { remarks: remark });
      toast.success(`${action === 'approve' ? 'Approved' : 'Rejected'} successfully`);
      setRemarkModal(null);
      fetchData();
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
  }

  async function doRevoke() {
    try {
      await api.post(`/hr/leave/${revokeModal.id}/revoke`, { remarks: revokeRemark || 'HR correction' });
      toast.success('Leave revoked. Balance refunded and attendance reset to Absent.');
      setRevokeModal(null);
      setRevokeRemark('');
      fetchData();
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed to revoke'); }
  }

  async function openChangeType(req) {
    if (leaveTypes.length === 0) {
      const res = await api.get('/hr/leave/types');
      setLeaveTypes(res.data.filter(t => t.is_active));
    }
    setChangeTypeModal(req);
    setChangeTypeLeaveTypeId('');
    setChangeTypeRemark('');
  }

  async function doChangeType() {
    if (!changeTypeLeaveTypeId) { toast.error('Please select a new leave type'); return; }
    try {
      const res = await api.post(`/hr/leave/${changeTypeModal.id}/change-type`, {
        new_leave_type_id: parseInt(changeTypeLeaveTypeId),
        remarks: changeTypeRemark || 'HR correction — wrong leave type applied',
      });
      toast.success(res.data.message);
      setChangeTypeModal(null);
      fetchData();
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed to change leave type'); }
  }

  const tabStyle = (active) => ({
    padding: '6px 14px', borderRadius: 8, border: 'none', cursor: 'pointer', fontWeight: 700, fontSize: 13,
    background: active ? 'var(--accent)' : 'var(--bg2)', color: active ? '#fff' : 'var(--text2)',
  });

  const inputStyle = { width: '100%', padding: '6px 10px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg2)', color: 'var(--text)', fontSize: 13, boxSizing: 'border-box' };

  function CountdownTimer({ seconds }) {
    const [secs, setSecs] = useState(seconds);
    useEffect(() => { const t = setInterval(() => setSecs(s => Math.max(0, s - 1)), 1000); return () => clearInterval(t); }, []);
    const h = Math.floor(secs / 3600), m = Math.floor((secs % 3600) / 60), s = secs % 60;
    return <span style={{ fontVariantNumeric: 'tabular-nums', color: secs < 3600 ? '#ef4444' : '#f59e0b', fontWeight: 600 }}>{`${h}h ${m}m ${s}s`}</span>;
  }

  function RequestCard({ req, type, showActions }) {
    const statusColors = { pending: '#f59e0b', approved: '#22c55e', auto_approved: '#3b82f6', rejected: '#ef4444', cancelled: '#94a3b8', revoked: '#8b5cf6' };
    return (
      <div id={`${type}-${req.id}`} style={{ background: 'var(--bg2)', borderRadius: 10, padding: '12px 14px', border: '1px solid var(--border)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10, flexWrap: 'wrap' }}>
          <div style={{ flex: 1 }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 4 }}>
              <div style={{ width: 30, height: 30, borderRadius: 8, background: 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#fff', fontWeight: 700, fontSize: 13 }}>
                {req.employee_name?.[0] || 'E'}
              </div>
              <div>
                <div style={{ fontWeight: 700, fontSize: 14, lineHeight: 1.25 }}>{req.employee_name}</div>
                <div style={{ fontSize: 11.5, color: 'var(--text3)' }}>{req.reference}</div>
              </div>
              <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 999, fontWeight: 700, background: `${statusColors[req.status] || '#f59e0b'}20`, color: statusColors[req.status] || '#f59e0b' }}>
                {(req.status || 'pending').replace('_', ' ').toUpperCase()}
              </span>
              {req.l1_approver_id && (
                <span style={{ fontSize: 10, fontWeight: 700, color: req.l1_status === 'approved' ? '#22c55e' : (req.l1_status === 'rejected' ? '#ef4444' : '#f59e0b'), marginLeft: 4, background: 'var(--bg)', padding: '2px 6px', borderRadius: 4, border: '1px solid var(--border)' }}>
                  L1: {req.l1_status ? req.l1_status.toUpperCase() : 'PENDING'}
                </span>
              )}
              {req.l2_approver_id && (
                <span style={{ fontSize: 10, fontWeight: 700, color: req.l2_status === 'approved' ? '#22c55e' : (req.l2_status === 'rejected' ? '#ef4444' : '#f59e0b'), marginLeft: 4, background: 'var(--bg)', padding: '2px 6px', borderRadius: 4, border: '1px solid var(--border)' }}>
                  L2: {req.l2_status ? req.l2_status.toUpperCase() : 'PENDING'}
                </span>
              )}
            </div>

            {type === 'leave' ? (
              <div style={{ fontSize: 13, color: 'var(--text2)' }}>
                <strong>{req.leave_type_name}</strong> · {req.from_date} → {req.to_date} · <strong>{formatLeaveDuration(req)}</strong>
                {req.reason && <div style={{ marginTop: 2, color: 'var(--text3)' }}>Reason: {req.reason}</div>}
              </div>
            ) : type === 'permission' ? (
              <div style={{ fontSize: 13, color: 'var(--text2)' }}>
                <strong>Permission ({req.duration_hours || 1} hr)</strong> · {req.date} · {req.session ? req.session.charAt(0).toUpperCase() + req.session.slice(1) : ''} Session
                {req.reason && <div style={{ marginTop: 2, color: 'var(--text3)' }}>Reason: {req.reason}</div>}
              </div>
            ) : (
              <div style={{ fontSize: 13, color: 'var(--text2)' }}>
                On-Duty · {req.date} · {req.from_time}–{req.to_time}
                {req.work_location && <span> · {req.work_location}</span>}
                {req.purpose && <div style={{ marginTop: 2, color: 'var(--text3)' }}>Purpose: {req.purpose}</div>}
              </div>
            )}

            {req.approver_remarks && (
              <div style={{ marginTop: 4, fontSize: 12, color: '#ef4444', fontStyle: 'italic' }}>Remarks: {req.approver_remarks}</div>
            )}
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, alignItems: 'flex-end' }}>
            {req.status === 'pending' && req.seconds_until_auto_approve > 0 && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 12 }}>
                <Clock size={12} style={{ color: '#f59e0b' }} />
                <CountdownTimer seconds={req.seconds_until_auto_approve} />
              </div>
            )}
            {showActions && req.status === 'pending' && (
              <div style={{ display: 'flex', gap: 6 }}>
                <button onClick={() => openAction(req, 'approve', type)}
                  style={{ background: '#dcfce7', color: '#16a34a', border: 'none', borderRadius: 8, padding: '5px 12px', cursor: 'pointer', fontWeight: 700, fontSize: 12.5, display: 'flex', alignItems: 'center', gap: 5 }}>
                  <CheckCircle size={14} /> Approve
                </button>
                <button onClick={() => openAction(req, 'reject', type)}
                  style={{ background: '#fee2e2', color: '#dc2626', border: 'none', borderRadius: 8, padding: '5px 12px', cursor: 'pointer', fontWeight: 700, fontSize: 12.5, display: 'flex', alignItems: 'center', gap: 5 }}>
                  <XCircle size={14} /> Reject
                </button>
              </div>
            )}
            {user?.is_superadmin && type === 'leave' && (req.status === 'approved' || req.status === 'auto_approved') && (
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  onClick={() => { setRevokeModal(req); setRevokeRemark(''); }}
                  style={{ background: '#fef3c7', color: '#d97706', border: '1px solid #f59e0b', borderRadius: 8, padding: '5px 10px', cursor: 'pointer', fontWeight: 700, fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}
                >
                  <RotateCcw size={13} /> Revoke
                </button>
                <button
                  onClick={() => openChangeType(req)}
                  style={{ background: '#eff6ff', color: '#2563eb', border: '1px solid #93c5fd', borderRadius: 8, padding: '5px 10px', cursor: 'pointer', fontWeight: 700, fontSize: 12, display: 'flex', alignItems: 'center', gap: 4 }}
                >
                  ⇄ Change Type
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  }

  const pendingCount = pendingLeave.length + pendingPerm.length + pendingOD.length;

  return (
    <Layout title="Approvals">
      <div style={{ padding: 0 }}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          <select value={selectedApprover} onChange={e => setSelectedApprover(e.target.value)} style={{ ...inputStyle, width: 'auto', minWidth: 210 }}>
            <option value=''>All Employees</option>
            {approvers.map(e => <option key={e.id} value={e.id}>{e.name} ({e.employee_id})</option>)}
          </select>
          <div style={{ display: 'flex', gap: 6 }}>
            <button style={tabStyle(tab === 'pending')} onClick={() => setTab('pending')}>
              Pending {pendingCount > 0 && <span style={{ background: '#ef4444', color: '#fff', borderRadius: 999, padding: '1px 6px', fontSize: 11, marginLeft: 4 }}>{pendingCount}</span>}
            </button>
            <button style={tabStyle(tab === 'history')} onClick={() => setTab('history')}>History</button>
            <button style={tabStyle(tab === 'sandwich')} onClick={() => setTab('sandwich')}>Sandwich Sundays</button>
          </div>
        </div>

        {loading ? (
          <div style={{ textAlign: 'center', padding: 40, color: 'var(--text3)' }}>Loading...</div>
        ) : tab === 'pending' ? (
          <div>
            {pendingLeave.length === 0 && pendingPerm.length === 0 && pendingOD.length === 0 ? (
              <div style={{ textAlign: 'center', padding: 40, color: 'var(--text3)' }}>
                <CheckCircle size={40} style={{ margin: '0 auto 12px', display: 'block', opacity: 0.3 }} />
                No pending approvals
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {pendingLeave.length > 0 && <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 1 }}>Leave Requests ({pendingLeave.length})</div>}
                {pendingLeave.map(r => <RequestCard key={r.id} req={r} type="leave" showActions />)}
                {pendingPerm.length > 0 && <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 1, marginTop: 6 }}>Permission Requests ({pendingPerm.length})</div>}
                {pendingPerm.map(r => <RequestCard key={r.id} req={r} type="permission" showActions />)}
                {pendingOD.length > 0 && <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 1, marginTop: 6 }}>On-Duty Requests ({pendingOD.length})</div>}
                {pendingOD.map(r => <RequestCard key={r.id} req={r} type="od" showActions />)}
              </div>
            )}
          </div>
        ) : tab === 'history' ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {[...allLeave.map(r => ({ ...r, _type: 'leave' })), ...allPerm.map(r => ({ ...r, _type: 'permission' })), ...allOD.map(r => ({ ...r, _type: 'od' }))]
              .filter(r => !selectedApprover || String(r.employee_id) === String(selectedApprover))
              .sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
              .map(r => <RequestCard key={`${r._type}-${r.id}`} req={r} type={r._type} showActions={false} />)}
          </div>
        ) : (() => {
            const filteredSandwich = sandwichLeaves.filter(item => {
              if (selectedApprover && String(item.employee_id) !== String(selectedApprover)) {
                return false;
              }
              if (showProcessedSandwich) return true;
              const isDeducted = item.current_status === 'sandwich_lop';
              const isIgnored = item.current_status === 'weekly_off' && item.reason && item.reason.includes('Ignored');
              return !isDeducted && !isIgnored;
            });

            return (
              <div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text2)' }}>Select Month/Year:</span>
                  <select value={sandwichMonth} onChange={e => setSandwichMonth(Number(e.target.value))} style={{ ...inputStyle, width: 'auto' }}>
                    {Array.from({ length: 12 }, (_, i) => (
                      <option key={i + 1} value={i + 1}>
                        {new Date(2026, i, 1).toLocaleString('default', { month: 'long' })}
                      </option>
                    ))}
                  </select>
                  <select value={sandwichYear} onChange={e => setSandwichYear(Number(e.target.value))} style={{ ...inputStyle, width: 'auto' }}>
                    {[2025, 2026, 2027].map(y => (
                      <option key={y} value={y}>{y}</option>
                    ))}
                  </select>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 13, color: 'var(--text2)', marginLeft: 'auto' }}>
                    <input 
                      type="checkbox" 
                      checked={showProcessedSandwich} 
                      onChange={e => setShowProcessedSandwich(e.target.checked)} 
                      style={{ cursor: 'pointer' }}
                    />
                    Show processed Sundays
                  </label>
                </div>

                {filteredSandwich.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: 40, color: 'var(--text3)' }}>
                    <CheckCircle size={40} style={{ margin: '0 auto 12px', display: 'block', opacity: 0.3 }} />
                    No pending sandwich leaves for this month
                  </div>
                ) : (
                  <div>
                    {/* Bulk Actions Panel */}
                    <div style={{
                      background: 'var(--bg2)',
                      borderRadius: 10,
                      padding: '10px 14px',
                      marginBottom: 10,
                      border: '1px dashed var(--accent)',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      flexWrap: 'wrap',
                      gap: 10
                    }}>
                      <div>
                        <div style={{ fontWeight: 700, fontSize: 14, color: 'var(--text)' }}>Bulk Decisions ({filteredSandwich.length} items)</div>
                        <div style={{ fontSize: 12, color: 'var(--text3)' }}>Apply deduction or exemption to all detected sandwich Sundays in one click.</div>
                      </div>
                      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                        <input
                          type="text"
                          placeholder="Bulk reason (optional)..."
                          value={bulkReason}
                          onChange={e => setBulkReason(e.target.value)}
                          style={{ ...inputStyle, width: 220 }}
                        />
                        <button
                          onClick={() => handleBulkSandwichDecision('deduct')}
                          disabled={bulkLoading}
                          style={{
                            background: '#fee2e2', color: '#dc2626', border: 'none', borderRadius: 8,
                            padding: '6px 14px', cursor: 'pointer', fontWeight: 700, fontSize: 12
                          }}
                        >
                          {bulkLoading ? 'Processing...' : 'Bulk Deduct LOP'}
                        </button>
                        <button
                          onClick={() => handleBulkSandwichDecision('ignore')}
                          disabled={bulkLoading}
                          style={{
                            background: '#dcfce7', color: '#16a34a', border: 'none', borderRadius: 8,
                            padding: '6px 14px', cursor: 'pointer', fontWeight: 700, fontSize: 12
                          }}
                        >
                          {bulkLoading ? 'Processing...' : 'Bulk Ignore'}
                        </button>
                      </div>
                    </div>

                    <div style={{ display: 'grid', gap: 8 }}>
                      {filteredSandwich.map(item => {
                        const key = `${item.employee_id}-${item.date}`;
                        const isDeducted = item.current_status === 'sandwich_lop';
                        const isIgnored = item.current_status === 'weekly_off' && item.reason && item.reason.includes('Ignored');
                        
                        return (
                          <div key={key} style={{ background: 'var(--bg2)', borderRadius: 10, padding: '12px 14px', border: '1px solid var(--border)' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                              <div>
                                <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 4 }}>
                                  <div style={{ width: 30, height: 30, borderRadius: 8, background: 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#fff', fontWeight: 700, fontSize: 13 }}>
                                    {item.employee_name?.[0] || 'E'}
                                  </div>
                                  <div>
                                    <div style={{ fontWeight: 700, fontSize: 14, lineHeight: 1.25 }}>{item.employee_name} ({item.employee_code})</div>
                                    <div style={{ fontSize: 12, color: 'var(--text3)' }}>
                                      Sandwich Date: <strong>{item.date}</strong> (Sunday)
                                    </div>
                                  </div>
                                  <span style={{
                                    fontSize: 11, padding: '2px 8px', borderRadius: 999, fontWeight: 700,
                                    background: isDeducted ? '#fee2e2' : isIgnored ? '#dcfce7' : 'var(--bg3)',
                                    color: isDeducted ? '#dc2626' : isIgnored ? '#16a34a' : 'var(--text2)'
                                  }}>
                                    {isDeducted ? 'DEDUCTED (LOP)' : isIgnored ? 'PAID (EXEMPTED)' : 'PENDING DECISION'}
                                  </span>
                                </div>
                                <div style={{ fontSize: 13, color: 'var(--text2)', marginBottom: 4 }}>
                                  Saturday: <span style={{ color: '#ef4444', fontWeight: 600 }}>{item.sat_status.toUpperCase()}</span> · 
                                  Monday: <span style={{ color: '#ef4444', fontWeight: 600 }}> {item.mon_status.toUpperCase()}</span>
                                </div>
                                {item.reason && (
                                  <div style={{ fontSize: 12, color: 'var(--text3)', fontStyle: 'italic' }}>
                                    Audit Log: {item.reason}
                                  </div>
                                )}
                              </div>

                              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 240 }}>
                                <input
                                  type="text"
                                  placeholder="Reason for exemption (optional)..."
                                  value={sandwichReason[key] || ''}
                                  onChange={e => setSandwichReason(prev => ({ ...prev, [key]: e.target.value }))}
                                  style={inputStyle}
                                />
                                <div style={{ display: 'flex', gap: 6 }}>
                                  <button
                                    onClick={() => handleSandwichDecision(item.employee_id, item.date, 'deduct')}
                                    style={{
                                      flex: 1, background: isDeducted ? '#fca5a5' : '#fee2e2', color: '#dc2626',
                                      border: 'none', borderRadius: 8, padding: '6px 10px', cursor: 'pointer',
                                      fontWeight: 700, fontSize: 12, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4
                                    }}
                                  >
                                    Deduct LOP
                                  </button>
                                  <button
                                    onClick={() => handleSandwichDecision(item.employee_id, item.date, 'ignore')}
                                    style={{
                                      flex: 1, background: isIgnored ? '#86efac' : '#dcfce7', color: '#16a34a',
                                      border: 'none', borderRadius: 8, padding: '6px 10px', cursor: 'pointer',
                                      fontWeight: 700, fontSize: 12, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4
                                    }}
                                  >
                                    Ignore
                                  </button>
                                </div>
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            );
          })()
        }
      </div>

      {/* Remark Modal */}
      {remarkModal && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)', zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <div style={{ background: 'var(--bg)', borderRadius: 16, padding: 28, width: 400, maxWidth: '95vw' }}>
            <h3 style={{ margin: '0 0 16px', fontWeight: 700 }}>{action === 'approve' ? '✓ Approve' : '✗ Reject'} Request</h3>
            <p style={{ margin: '0 0 12px', color: 'var(--text2)', fontSize: 13 }}>
              {remarkModal.req.employee_name} · {remarkModal.type === 'leave' ? `${remarkModal.req.leave_type_name} (${remarkModal.req.from_date}–${remarkModal.req.to_date} · ${formatLeaveDuration(remarkModal.req)})` : remarkModal.type === 'permission' ? `Permission (${remarkModal.req.date} · ${remarkModal.req.session?.toUpperCase()} session)` : `On-Duty (${remarkModal.req.date})`}
            </p>
            <textarea value={remark} onChange={e => setRemark(e.target.value)}
              placeholder={action === 'approve' ? 'Add remarks (optional)...' : 'Reason for rejection...'}
              style={{ ...inputStyle, minHeight: 80, resize: 'vertical' }} />
            <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
              <button onClick={() => setRemarkModal(null)} className="btn" style={{ flex: 1, background: 'var(--bg3)', border: 'none' }}>Cancel</button>
              <button onClick={doAction} className="btn btn-primary" style={{ flex: 1, background: action === 'approve' ? '#22c55e' : '#ef4444' }}>
                {action === 'approve' ? 'Confirm Approve' : 'Confirm Reject'}
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Revoke Modal */}
      {revokeModal && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)', zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
          <div style={{ background: 'var(--bg)', borderRadius: 16, padding: 28, width: 460, maxWidth: '95vw', boxShadow: '0 20px 60px rgba(0,0,0,0.3)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <div style={{ width: 36, height: 36, borderRadius: 10, background: '#fef3c7', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                <RotateCcw size={18} style={{ color: '#d97706' }} />
              </div>
              <h3 style={{ margin: 0, fontWeight: 700, fontSize: 16 }}>Revoke Approved Leave</h3>
            </div>

            <div style={{ background: 'var(--bg2)', borderRadius: 10, padding: '12px 14px', marginBottom: 14 }}>
              <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>{revokeModal.employee_name}</div>
              <div style={{ fontSize: 13, color: 'var(--text2)' }}>
                {revokeModal.leave_type_name} · {revokeModal.from_date} → {revokeModal.to_date} · <strong>{formatLeaveDuration(revokeModal)}</strong>
              </div>
            </div>

            <div style={{ background: '#fffbeb', border: '1px solid #f59e0b', borderRadius: 10, padding: '12px 14px', marginBottom: 16, fontSize: 12, color: '#92400e', lineHeight: 1.6 }}>
              <div style={{ fontWeight: 700, marginBottom: 4 }}>⚠ This action will:</div>
              <div>✦ Refund <strong>{formatLeaveDuration(revokeModal)}</strong> back to {revokeModal.employee_name}'s {revokeModal.leave_type_name} balance</div>
              <div>✦ Reset attendance for those dates from <strong>Leave → Absent</strong></div>
              <div>✦ Notify the employee via in-app notification</div>
              <div style={{ marginTop: 6, color: '#78350f' }}>After revoking, apply the correct leave type for the same dates.</div>
            </div>

            <textarea
              value={revokeRemark}
              onChange={e => setRevokeRemark(e.target.value)}
              placeholder="Reason for revoking (e.g. Wrong leave type applied by employee)..."
              style={{ width: '100%', padding: '10px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg2)', color: 'var(--text)', fontSize: 13, boxSizing: 'border-box', minHeight: 80, resize: 'vertical' }}
            />

            <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
              <button
                onClick={() => setRevokeModal(null)}
                style={{ flex: 1, padding: '10px', borderRadius: 8, border: 'none', background: 'var(--bg3)', color: 'var(--text)', cursor: 'pointer', fontWeight: 700, fontSize: 13 }}
              >
                Cancel
              </button>
              <button
                onClick={doRevoke}
                style={{ flex: 1, padding: '10px', borderRadius: 8, border: 'none', background: '#d97706', color: '#fff', cursor: 'pointer', fontWeight: 700, fontSize: 13, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 6 }}
              >
                <RotateCcw size={14} /> Confirm Revoke
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Change Type Modal */}
      {changeTypeModal && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)', zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
          <div style={{ background: 'var(--bg)', borderRadius: 16, padding: 28, width: 460, maxWidth: '95vw', boxShadow: '0 20px 60px rgba(0,0,0,0.3)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <div style={{ width: 36, height: 36, borderRadius: 10, background: '#eff6ff', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>⇄</div>
              <h3 style={{ margin: 0, fontWeight: 700, fontSize: 16 }}>Change Leave Type</h3>
            </div>

            <div style={{ background: 'var(--bg2)', borderRadius: 10, padding: '12px 14px', marginBottom: 14 }}>
              <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>{changeTypeModal.employee_name}</div>
              <div style={{ fontSize: 13, color: 'var(--text2)' }}>
                Current: <strong style={{ color: '#d97706' }}>{changeTypeModal.leave_type_name}</strong>
                {' · '}{changeTypeModal.from_date} → {changeTypeModal.to_date}
                {' · '}<strong>{formatLeaveDuration(changeTypeModal)}</strong>
              </div>
            </div>

            <div style={{ marginBottom: 14 }}>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 700, color: 'var(--text2)', marginBottom: 6 }}>CHANGE TO</label>
              <select
                value={changeTypeLeaveTypeId}
                onChange={e => setChangeTypeLeaveTypeId(e.target.value)}
                style={{ width: '100%', padding: '10px 12px', borderRadius: 8, border: `2px solid ${changeTypeLeaveTypeId ? '#2563eb' : 'var(--border)'}`, background: 'var(--bg2)', color: 'var(--text)', fontSize: 13, boxSizing: 'border-box', outline: 'none' }}
              >
                <option value=''>— Select new leave type —</option>
                {leaveTypes
                  .filter(t => t.id !== changeTypeModal.leave_type_id)
                  .map(t => (
                    <option key={t.id} value={t.id}>{t.name} ({t.code})</option>
                  ))
                }
              </select>
            </div>

            <div style={{ background: '#eff6ff', border: '1px solid #93c5fd', borderRadius: 10, padding: '10px 14px', marginBottom: 14, fontSize: 12, color: '#1e40af', lineHeight: 1.6 }}>
              ℹ This will: refund the old <strong>{changeTypeModal.leave_type_name}</strong> balance, deduct from the new leave type's balance, and keep attendance as Leave. Payroll will recalculate correctly on next run.
            </div>

            <textarea
              value={changeTypeRemark}
              onChange={e => setChangeTypeRemark(e.target.value)}
              placeholder="Reason (e.g. Employee applied wrong leave type)..."
              style={{ width: '100%', padding: '10px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--bg2)', color: 'var(--text)', fontSize: 13, boxSizing: 'border-box', minHeight: 70, resize: 'vertical' }}
            />

            <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
              <button
                onClick={() => setChangeTypeModal(null)}
                style={{ flex: 1, padding: '10px', borderRadius: 8, border: 'none', background: 'var(--bg3)', color: 'var(--text)', cursor: 'pointer', fontWeight: 700, fontSize: 13 }}
              >
                Cancel
              </button>
              <button
                onClick={doChangeType}
                disabled={!changeTypeLeaveTypeId}
                style={{ flex: 1, padding: '10px', borderRadius: 8, border: 'none', background: changeTypeLeaveTypeId ? '#2563eb' : '#93c5fd', color: '#fff', cursor: changeTypeLeaveTypeId ? 'pointer' : 'not-allowed', fontWeight: 700, fontSize: 13 }}
              >
                ⇄ Confirm Change
              </button>
            </div>
          </div>
        </div>
      )}
      {confirmModal}
    </Layout>
  );
}
