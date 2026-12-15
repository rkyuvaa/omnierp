import { useState, useEffect } from 'react';
import api, { getErrorMessage } from '../../utils/api';
import Layout from '../../components/Layout';
import toast from 'react-hot-toast';
import { useAuth } from '../../hooks/useAuth';
import { 
  ChevronLeft, 
  ChevronRight, 
  Download, 
  Filter, 
  AlertCircle, 
  Search, 
  Calendar, 
  RefreshCw, 
  Check,
  Users,
  Upload,
  MapPin,
  Camera,
  X,
  Building2
} from 'lucide-react';

const STATUS_CONFIG = {
  present:    { label: 'P',   bg: '#f0fdf4', border: '#bbf7d0', color: '#166534', full: 'Present' },
  leave:      { label: 'L',   bg: '#eef2ff', border: '#c7d2fe', color: '#3730a3', full: 'On Leave' },
  absent:     { label: 'A',   bg: '#fef2f2', border: '#fecaca', color: '#991b1b', full: 'Absent' },
  half_day:   { label: 'H',   bg: '#fff7ed', border: '#fed7aa', color: '#9a3412', full: 'Half Day' },
  on_duty:    { label: 'OD',  bg: '#ecfeff', border: '#a5f3fc', color: '#155e75', full: 'On Duty' },
  holiday:    { label: 'HOL', bg: '#fffbeb', border: '#fde68a', color: '#b45309', full: 'Holiday' },
  weekly_off: { label: 'WO',  bg: '#f8fafc', border: '#e2e8f0', color: '#64748b', full: 'Weekly Off' },
};

const MONTH_NAMES = ['January','February','March','April','May','June','July','August','September','October','November','December'];

function getInitials(name) {
  if (!name) return '';
  const parts = name.trim().split(/\s+/);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }
  return parts[0].slice(0, 2).toUpperCase();
}

function getAvatarBg() {
  return '#166534';
}

export default function Attendance() {
  const { user } = useAuth();
  const hrPerms = user?.module_permissions?.hr;
  const attMenu = hrPerms?.menus?.['/hr/attendance'];
  const isHRAdmin = Boolean(
    user?.is_superadmin ||
    hrPerms?.can_edit ||
    hrPerms?.can_delete ||
    (hrPerms?.scope !== 'own' && (
      hrPerms?.scope === 'all' ||
      attMenu?.edit ||
      attMenu?.delete ||
      attMenu?.create
    ))
  );
  const today = new Date();
  const [month, setMonth] = useState(today.getMonth() + 1);
  const [year, setYear] = useState(today.getFullYear());
  const [employees, setEmployees] = useState([]);
  const [records, setRecords] = useState({});
  const [punches, setPunches] = useState([]);
  const [tab, setTab] = useState('grid');
  const [selectedSelfie, setSelectedSelfie] = useState(null);
  const [loading, setLoading] = useState(true);
  const [branches, setBranches] = useState([]);
  const [departments, setDepartments] = useState([]);
  const [filterBranch, setFilterBranch] = useState('');
  const [filterDept, setFilterDept] = useState('');
  const [searchTerm, setSearchTerm] = useState('');
  const [tooltip, setTooltip] = useState(null);
  const [correcting, setCorrecting] = useState(null);
  const [correctForm, setCorrectForm] = useState({});
  const [dayPunches, setDayPunches] = useState([]);
  const [loadingPunches, setLoadingPunches] = useState(false);
  const [existingRecord, setExistingRecord] = useState(null);
  const [violations, setViolations] = useState({});
  const [configs, setConfigs] = useState({});
  const [scanning, setScanning] = useState(false);
  const [holidays, setHolidays] = useState([]);
  const [hoveredCol, setHoveredCol] = useState(null);
  const [importOpen, setImportOpen] = useState(false);
  const [selectedFile, setSelectedFile] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [importResults, setImportResults] = useState(null);
  const [savingCorrection, setSavingCorrection] = useState(false);

  useEffect(() => { fetchData(); }, [month, year, filterBranch, filterDept]);
  useEffect(() => {
    api.get('/branches/').then(r => setBranches(r.data));
    api.get('/departments/').then(r => setDepartments(r.data));
    api.get('/hr/config/').then(r => setConfigs(r.data));
  }, []);

  async function fetchData() {
    setLoading(true);
    try {
      const params = { month, year };
      if (filterBranch) params.branch_id = filterBranch;
      if (filterDept) params.department_id = filterDept;
      const [emps, recs, hols, pchs] = await Promise.all([
        api.get('/hr/employees/', { params: { branch_id: filterBranch || undefined, department_id: filterDept || undefined, is_active: true } }),
        api.get('/hr/attendance/records', { params }),
        api.get('/hr/holidays/', { params: { month, year } }),
        api.get('/hr/attendance/punches', { params }),
      ]);
      let empsData = emps.data;
      const returnedEmpIds = new Set(Object.keys(recs.data || {}).map(Number));
      if (!isHRAdmin) {
        if (returnedEmpIds.size > 0) {
          empsData = empsData.filter(e => returnedEmpIds.has(e.id));
        } else if (user?.employee_id) {
          empsData = empsData.filter(e => e.id === user.employee_id);
        }
      }
      setEmployees(empsData);
      setRecords(recs.data);
      setHolidays(hols.data || []);
      setPunches(pchs.data || []);
    } catch (err) {
      toast.error('Failed to load attendance');
    }
    finally { setLoading(false); }
  }

  async function recomputeRecords() {
    if (!window.confirm('Recompute all records for this month? This will update statuses based on current shift rules.')) return;
    setLoading(true);
    try {
      await api.post('/hr/attendance/recompute', { month, year });
      toast.success('Month recomputed successfully');
      fetchData();
    } catch { toast.error('Failed to recompute'); setLoading(false); }
  }

  const workDays = configs.working_days || ['Mon','Tue','Wed','Thu','Fri','Sat'];
  const todayDate = new Date().setHours(0,0,0,0);

  const getEffStatus = (d, recs, emp = null) => {
    const r = recs[d.dayStr];
    if (r?.status) {
      if (r.status === 'late') return 'present';
      return r.status;
    }
    
    // Check if it's a holiday
    const isHol = holidays.find(h => h.date === d.dayStr && (!h.branch_id || h.branch_id === emp?.branch_id));
    if (isHol) return 'holiday';

    if (!workDays.includes(d.dayOfWeek)) return 'weekly_off';
    if (new Date(d.dayStr) < todayDate) return 'absent';
    return null;
  };

  function prevMonth() {
    if (month === 1) { setMonth(12); setYear(y => y - 1); }
    else setMonth(m => m - 1);
  }
  function nextMonth() {
    if (month === 12) { setMonth(1); setYear(y => y + 1); }
    else setMonth(m => m + 1);
  }

  const daysInMonth = new Date(year, month, 0).getDate();
  const days = Array.from({ length: daysInMonth }, (_, i) => {
    const d = new Date(year, month - 1, i + 1);
    return { num: i + 1, dayStr: d.toLocaleDateString('en-CA'), dayOfWeek: d.toLocaleDateString('en-US', { weekday: 'short' }) };
  });

  async function openCorrect(emp, day) {
    const existing = records[String(emp.id)]?.[day.dayStr];
    setExistingRecord(existing || null);
    setCorrecting({ emp, day });
    setCorrectForm({
      status: existing?.status || 'present',
      check_in: existing?.check_in ? existing.check_in.slice(0, 16) : '',
      check_out: existing?.check_out ? existing.check_out.slice(0, 16) : '',
      correction_reason: '',
    });

    // Fetch raw punches for this day as a helpful reference
    setDayPunches([]);
    setLoadingPunches(true);
    try {
      const res = await api.get(`/hr/attendance/punches/${emp.id}?target_date=${day.dayStr}`);
      setDayPunches(res.data || []);
    } catch (e) {
      console.error("Failed to load raw punches", e);
    } finally {
      setLoadingPunches(false);
    }
  }

  const handleAutofillPunches = () => {
    if (dayPunches.length === 0) return;
    const first = dayPunches[0].punch_time;
    const formatToLocalInput = (dtStr) => {
      if (!dtStr) return '';
      const [datePart, timePart] = dtStr.split(' ');
      if (!timePart) return dtStr.slice(0, 16).replace(' ', 'T');
      return `${datePart}T${timePart.slice(0, 5)}`;
    };

    const checkInVal = formatToLocalInput(first);
    let checkOutVal = '';
    if (dayPunches.length > 1) {
      const firstTime = new Date(first.replace(' ', 'T'));
      const lastTime = new Date(dayPunches[dayPunches.length - 1].punch_time.replace(' ', 'T'));
      if ((lastTime - firstTime) >= 300000) { // 5 minutes check
        checkOutVal = formatToLocalInput(dayPunches[dayPunches.length - 1].punch_time);
      }
    }
    
    setCorrectForm({
      ...correctForm,
      check_in: checkInVal,
      check_out: checkOutVal,
      correction_reason: 'Autofilled from raw punches',
    });
    toast.success('Times autofilled from raw punches!');
  };

  const handleRecalculateAuto = async () => {
    if (!confirm('This will clear the manual override and automatically calculate this day based on active leave, holiday, and raw punches. Proceed?')) return;
    try {
      await api.post('/hr/attendance/recalculate-day', {
        employee_id: correcting.emp.id,
        date: correcting.day.dayStr,
      });
      toast.success('Attendance recomputed automatically!');
      setCorrecting(null);
      fetchData();
    } catch (e) {
      toast.error('Failed to recalculate attendance');
    }
  };

  async function saveCorrection() {
    if (!correctForm.correction_reason?.trim()) { toast.error('Please enter a reason'); return; }
    setSavingCorrection(true);
    try {
      await api.post('/hr/attendance/correct', {
        employee_id: correcting.emp.id,
        date: correcting.day.dayStr,
        status: correctForm.status,
        check_in: correctForm.check_in?.trim() ? correctForm.check_in : null,
        check_out: correctForm.check_out?.trim() ? correctForm.check_out : null,
        correction_reason: correctForm.correction_reason.trim(),
      });
      toast.success('Attendance corrected');
      setCorrecting(null);
      fetchData();
    } catch (err) {
      toast.error(getErrorMessage(err, 'Failed to save correction'));
    } finally {
      setSavingCorrection(false);
    }
  }

  async function downloadTemplate() {
    try {
      toast.loading('Generating template...', { id: 'template-download' });
      const response = await api.get('/hr/attendance/import/template', { responseType: 'blob' });
      const url = window.URL.createObjectURL(new Blob([response.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', `attendance_import_template.xlsx`);
      document.body.appendChild(link);
      link.click();
      link.parentNode.removeChild(link);
      toast.success('Template downloaded successfully!', { id: 'template-download' });
    } catch (err) {
      toast.error('Failed to download template', { id: 'template-download' });
    }
  }

  async function handleUpload(e) {
    e.preventDefault();
    if (!selectedFile) {
      toast.error('Please select an Excel file first');
      return;
    }

    setUploading(true);
    setImportResults(null);
    const formData = new FormData();
    formData.append('file', selectedFile);

    try {
      const res = await api.post('/hr/attendance/import/excel', formData, {
        headers: { 'Content-Type': 'multipart/form-data' }
      });
      setImportResults(res.data);
      if (res.data.errors && res.data.errors.length > 0) {
        toast.error(`Imported ${res.data.imported} records, but encountered ${res.data.errors.length} errors`);
      } else {
        toast.success(`Successfully imported ${res.data.imported} attendance records!`);
      }
      fetchData();
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Failed to upload attendance file');
    } finally {
      setUploading(false);
    }
  }

  function runViolationScan() {
    if (configs.enable_sandwich_highlight === false) return;
    setScanning(true);
    const v = {};

    employees.forEach(emp => {
      const empRecs = records[String(emp.id)] || {};
      const empVs = [];
      let isIrregular = false;
      
      // Regularity Check: Has any LOP (Absent or Unpaid Leave)?
      if (configs.regular_employee_check !== false) {
        // Check both actual records and effective absences
        days.forEach(d => {
          if (new Date(d.dayStr) >= todayDate) return;
          const status = getEffStatus(d, empRecs, emp);
          const r = empRecs[d.dayStr];
          if (status === 'absent' || (status === 'leave' && r?.is_paid === false)) {
            isIrregular = true;
          }
        });
      }

      // Sandwich Scan
      for (let i = 1; i < days.length - 1; i++) {
        const d = days[i];
        const status = getEffStatus(d, empRecs, emp);
        
        if (status === 'weekly_off' || status === 'holiday') {
          // If irregular, flag all holidays as potential LOP
          if (isIrregular && status === 'holiday') {
             empVs.push({ dayStr: d.dayStr, type: 'irregular', label: 'Non-regular employee: Review holiday pay' });
          }

          // Check before: last working day
          let before = null;
          for (let j = i - 1; j >= 0; j--) {
            const s = getEffStatus(days[j], empRecs, emp);
            if (s !== 'weekly_off' && s !== 'holiday') { before = s; break; }
          }
          // Check after: next working day
          let after = null;
          for (let j = i + 1; j < days.length; j++) {
            const s = getEffStatus(days[j], empRecs, emp);
            if (s !== 'weekly_off' && s !== 'holiday') { after = s; break; }
          }
          
          if (before === 'absent' && after === 'absent') {
            empVs.push({ dayStr: d.dayStr, type: 'sandwich', label: 'Potential Sandwich LOP' });
          }
        }
      }
      if (empVs.length > 0) v[emp.id] = empVs;
    });
    setViolations(v);
    setScanning(false);
    toast.success('Violation scan complete');
  }

  const handleExport = () => {
    // 1. Headers
    const headers = [
      'Employee Name',
      'Employee ID',
      ...days.map(d => `${d.dayOfWeek} ${d.num}`),
      'P',
      'A',
      'LV',
      'HOL',
      'WO'
    ];

    // 2. Rows
    const csvRows = [headers.map(h => `"${h}"`).join(',')];

    filteredEmployees.forEach(emp => {
      const empRecs = records[String(emp.id)] || {};
      
      let pCount = 0, aCount = 0, lvCount = 0, holCount = 0, woCount = 0;
      const dayLabels = days.map(d => {
        const s = getEffStatus(d, empRecs, emp);
        const cfg = s ? STATUS_CONFIG[s] : null;
        
        const rec = empRecs[d.dayStr];
        const hasPaidLeave = !!rec?.leave_request_id && rec?.is_paid !== false;
        const isHalfLeave = rec?.is_half_day;

        if (s === 'present' || s === 'late' || s === 'on_duty') pCount += 1;
        else if (s === 'half_day') {
          pCount += 0.5;
          if (hasPaidLeave && isHalfLeave) {
            lvCount += 0.5;
          } else {
            aCount += 0.5;
          }
        }
        else if (s === 'absent') aCount += 1;
        else if (s === 'leave') {
          if (rec?.is_paid === false) {
            aCount += isHalfLeave ? 0.5 : 1.0;
          } else {
            lvCount += isHalfLeave ? 0.5 : 1.0;
            if (isHalfLeave) { aCount += 0.5; }
          }
        }
        else if (s === 'holiday') holCount += 1;
        else if (s === 'weekly_off') woCount += 1;
        
        return cfg ? cfg.label : '';
      });

      const escapedName = emp.name.replace(/"/g, '""');
      const escapedId = emp.employee_id.replace(/"/g, '""');

      const row = [
        `"${escapedName}"`,
        `"${escapedId}"`,
        ...dayLabels.map(l => `"${l}"`),
        pCount,
        aCount,
        lvCount,
        holCount,
        woCount
      ];
      csvRows.push(row.join(','));
    });

    // 3. Trigger download with UTF-8 BOM so Excel opens it correctly
    const BOM = new Uint8Array([0xEF, 0xBB, 0xBF]);
    const blob = new Blob([BOM, csvRows.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    
    const monthName = MONTH_NAMES[month - 1] || 'month';
    link.setAttribute('download', `attendance_export_${monthName}_${year}.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    toast.success('Attendance exported successfully!');
  };

  const handleExportDetailed = () => {
    // 1. Headers
    const headers = [
      'Employee ID',
      'Employee Name',
      'Branch',
      'Department',
      'Date',
      'Day',
      'Shift',
      'Status',
      'Check In',
      'Check Out',
      'Hours Worked',
      'Irregularity / Issue',
      'Policy Alerts'
    ];

    // 2. Rows
    const csvRows = [headers.map(h => `"${h}"`).join(',')];

    filteredEmployees.forEach(emp => {
      const empRecs = records[String(emp.id)] || {};
      const empViolations = violations[emp.id] || [];

      days.forEach(d => {
        const rec = empRecs[d.dayStr];
        const status = getEffStatus(d, empRecs, emp);
        const cfg = status ? STATUS_CONFIG[status] : null;
        const statusLabel = cfg ? cfg.full : 'No Record';

        let checkInVal = '—';
        let checkOutVal = '—';
        let hoursWorkedVal = '—';
        let issue = 'OK';

        // Find violation
        const v = empViolations.find(x => x.dayStr === d.dayStr);
        const policyAlert = v ? v.label : '—';

        if (rec) {
          if (rec.check_in) {
            try {
              const dateObj = new Date(rec.check_in);
              if (!isNaN(dateObj.getTime())) {
                checkInVal = dateObj.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true });
              } else {
                checkInVal = rec.check_in;
              }
            } catch (e) {
              checkInVal = rec.check_in;
            }
          }
          if (rec.check_out) {
            try {
              const dateObj = new Date(rec.check_out);
              if (!isNaN(dateObj.getTime())) {
                checkOutVal = dateObj.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true });
              } else {
                checkOutVal = rec.check_out;
              }
            } catch (e) {
              checkOutVal = rec.check_out;
            }
          }
          if (rec.hours_worked !== null && rec.hours_worked !== undefined) {
            hoursWorkedVal = rec.hours_worked;
          }

          // Ghost Punch / Missing Checkout Detection:
          // If marked Present or Late, but has no checkout OR checkout is less than 60 mins from checkin.
          if (status === 'present' || status === 'late' || status === 'half_day') {
            if (rec.check_in && !rec.check_out) {
              issue = 'Missing Check-Out';
            } else if (!rec.check_in && rec.check_out) {
              issue = 'Missing Check-In';
            } else if (rec.check_in && rec.check_out) {
              const inMs = new Date(rec.check_in).getTime();
              const outMs = new Date(rec.check_out).getTime();
              const diffMins = Math.round((outMs - inMs) / 60000);
              if (diffMins >= 0 && diffMins < 60) {
                issue = `Suspicious: Only ${diffMins} min in office`;
              }
            } else {
              issue = 'Status marked but no punches';
            }
          } else {
            // Other status with punches (e.g. absent but check_in present)
            if (rec.check_in && !rec.check_out) {
              issue = `Punch In during ${statusLabel}`;
            } else if (!rec.check_in && rec.check_out) {
              issue = `Punch Out during ${statusLabel}`;
            } else if (rec.check_in && rec.check_out) {
              issue = `Punched during ${statusLabel}`;
            } else {
              issue = statusLabel;
            }
          }
        } else {
          if (status === 'present' || status === 'late' || status === 'half_day') {
            issue = `No punch records but marked ${statusLabel}`;
          } else {
            issue = statusLabel;
          }
        }

        const escapedName = (emp.name || '').replace(/"/g, '""');
        const escapedId = (emp.employee_id || '').replace(/"/g, '""');
        const escapedBranch = (emp.branch_name || '').replace(/"/g, '""');
        const escapedDept = (emp.department_name || '').replace(/"/g, '""');
        const escapedShift = (emp.shift_name || '').replace(/"/g, '""');
        const escapedStatus = (statusLabel || '').replace(/"/g, '""');
        const escapedCheckIn = checkInVal.replace(/"/g, '""');
        const escapedCheckOut = checkOutVal.replace(/"/g, '""');
        const escapedIssue = issue.replace(/"/g, '""');
        const escapedAlert = policyAlert.replace(/"/g, '""');

        const row = [
          `"${escapedId}"`,
          `"${escapedName}"`,
          `"${escapedBranch}"`,
          `"${escapedDept}"`,
          `"${d.dayStr}"`,
          `"${d.dayOfWeek}"`,
          `"${escapedShift}"`,
          `"${escapedStatus}"`,
          `"${escapedCheckIn}"`,
          `"${escapedCheckOut}"`,
          `"${hoursWorkedVal}"`,
          `"${escapedIssue}"`,
          `"${escapedAlert}"`
        ];
        csvRows.push(row.join(','));
      });
    });

    const BOM = new Uint8Array([0xEF, 0xBB, 0xBF]);
    const blob = new Blob([BOM, csvRows.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    
    const monthName = MONTH_NAMES[month - 1] || 'month';
    link.setAttribute('download', `detailed_attendance_export_${monthName}_${year}.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    toast.success('Detailed attendance exported successfully!');
  };

  const downloadCsv = (headers, rows, filename, successMsg) => {
    const escapeCell = (val) => `"${String(val ?? '').replace(/"/g, '""')}"`;
    const csvLines = [headers.map(escapeCell).join(','), ...rows.map(r => r.map(escapeCell).join(','))];
    const BOM = new Uint8Array([0xEF, 0xBB, 0xBF]);
    const blob = new Blob([BOM, csvLines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    link.setAttribute('download', filename);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    toast.success(successMsg);
  };

  const handleExportPunchesSummary = () => {
    if (filteredPunches.length === 0) {
      toast.error('No raw punches found for this period');
      return;
    }
    const byEmp = new Map();
    filteredPunches.forEach(p => {
      const key = `${p.employee_id || p.employee_code}`;
      const dt = new Date(p.punch_time);
      const dayKey = !isNaN(dt) ? dt.toISOString().slice(0, 10) : String(p.punch_time).slice(0, 10);
      if (!byEmp.has(key)) {
        byEmp.set(key, {
          code: p.employee_code || '',
          name: p.employee_name || '',
          days: new Set(),
          total: 0,
          mobile: 0,
          biometric: 0,
          firstMs: null,
          lastMs: null,
          firstStr: '',
          lastStr: '',
        });
      }
      const entry = byEmp.get(key);
      entry.total += 1;
      entry.days.add(dayKey);
      if (p.source === 'mobile') entry.mobile += 1;
      else entry.biometric += 1;

      const ms = dt.getTime();
      const formatted = !isNaN(ms) ? dt.toLocaleString('en-IN') : String(p.punch_time || '');
      if (!isNaN(ms)) {
        if (entry.firstMs === null || ms < entry.firstMs) {
          entry.firstMs = ms;
          entry.firstStr = formatted;
        }
        if (entry.lastMs === null || ms > entry.lastMs) {
          entry.lastMs = ms;
          entry.lastStr = formatted;
        }
      }
    });

    const headers = [
      'Employee ID', 'Employee Name', 'Days Punched', 'Total Punches',
      'Mobile Punches', 'Biometric Punches', 'First Punch', 'Last Punch'
    ];
    const rows = Array.from(byEmp.values()).map(e => [
      e.code, e.name, e.days.size, e.total, e.mobile, e.biometric, e.firstStr, e.lastStr
    ]);
    const monthName = MONTH_NAMES[month - 1] || 'month';
    downloadCsv(headers, rows, `raw_punch_summary_${monthName}_${year}.csv`, 'Raw punch summary exported!');
  };

  const handleExportPunchesDetailed = () => {
    if (filteredPunches.length === 0) {
      toast.error('No raw punches found for this period');
      return;
    }
    const headers = [
      'Employee ID', 'Employee Name', 'Date', 'Day', 'Punch Time',
      'Source / Device', 'Location Details', 'Latitude', 'Longitude'
    ];
    const rows = filteredPunches.map(p => {
      const dt = new Date(p.punch_time);
      const valid = !isNaN(dt);
      const dateStr = valid ? dt.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : String(p.punch_time || '');
      const dayStr = valid ? dt.toLocaleDateString('en-IN', { weekday: 'short' }) : '';
      const timeStr = valid ? dt.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
      const sourceLabel = p.source === 'mobile' ? 'Mobile' : 'Biometric';
      const loc = p.source === 'mobile' ? (p.location_name || 'GPS Coordinates Available') : 'Biometric Terminal';
      return [
        p.employee_code || '',
        p.employee_name || '',
        dateStr,
        dayStr,
        timeStr,
        sourceLabel,
        loc,
        p.latitude ?? '',
        p.longitude ?? ''
      ];
    });
    const monthName = MONTH_NAMES[month - 1] || 'month';
    downloadCsv(headers, rows, `raw_punch_details_${monthName}_${year}.csv`, 'Raw punch details exported!');
  };


  // Filter employees based on search
  const filteredEmployees = employees.filter(emp => 
    emp.name.toLowerCase().includes(searchTerm.toLowerCase()) ||
    emp.employee_id.toLowerCase().includes(searchTerm.toLowerCase())
  );

  const filteredPunches = punches.filter(p => 
    p.employee_name.toLowerCase().includes(searchTerm.toLowerCase()) ||
    p.employee_code.toLowerCase().includes(searchTerm.toLowerCase())
  );

  const inputStyle = { 
    width: '100%', 
    padding: '5px 10px', 
    borderRadius: 8, 
    border: '1px solid var(--border)', 
    background: 'var(--bg2)', 
    color: 'var(--text)', 
    fontSize: 12.5, 
    boxSizing: 'border-box',
    fontFamily: 'inherit',
    outline: 'none',
    transition: 'border-color 0.2s'
  };

  return (
    <Layout title="Attendance">
      <div style={{ padding: 0 }}>
        {/* Tab Switcher & Month Navigator */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderBottom: '1px solid var(--border)', marginBottom: 8, paddingBottom: 2 }}>
          {isHRAdmin ? (
            <div style={{ display: 'flex', gap: 16 }}>
              {['grid', 'punches'].map(t => (
                <button 
                  key={t}
                  onClick={() => setTab(t)}
                  style={{ 
                    padding: '6px 4px', 
                    background: 'none', 
                    border: 'none', 
                    borderBottom: tab === t ? '2px solid var(--accent)' : '2px solid transparent',
                    color: tab === t ? 'var(--accent)' : 'var(--text3)',
                    fontWeight: 700,
                    fontSize: 12,
                    cursor: 'pointer',
                    textTransform: 'capitalize'
                  }}
                >
                  {t === 'grid' ? 'Monthly Sheet' : 'Raw Punch Log'}
                </button>
              ))}
            </div>
          ) : <div />}

          {/* Month Selector (Shrunk by 20%) */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 4, background: 'var(--bg2)', border: '1px solid rgba(226, 232, 240, 0.8)', borderRadius: 8, padding: '2px', boxShadow: '0 1px 3px rgba(0,0,0,0.02)', flexShrink: 0 }}>
            <button onClick={prevMonth} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--text2)', display: 'flex', alignItems: 'center', padding: '4px', borderRadius: '5px', transition: 'background-color 0.2s' }} onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--bg3)'} onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}><ChevronLeft size={13} /></button>
            <span style={{ fontWeight: 700, fontSize: 12.5, minWidth: 105, textAlign: 'center', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 5 }}>
              <Calendar size={12} style={{ color: 'var(--accent)' }} />
              {MONTH_NAMES[month - 1]} {year}
            </span>
            <button onClick={nextMonth} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--text2)', display: 'flex', alignItems: 'center', padding: '4px', borderRadius: '5px', transition: 'background-color 0.2s' }} onMouseEnter={e => e.currentTarget.style.backgroundColor = 'var(--bg3)'} onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}><ChevronRight size={13} /></button>
          </div>
        </div>

        {/* Controls / Filter Bar */}
        <div style={{ display: 'flex', gap: 6, marginBottom: 8, flexWrap: 'wrap', overflowX: 'auto', alignItems: 'center', paddingBottom: '2px', width: '100%' }}>

          {/* Search Box */}
          {isHRAdmin && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, background: 'var(--bg2)', border: '1px solid rgba(226, 232, 240, 0.8)', borderRadius: 8, padding: '5px 10px', minWidth: 150, flex: '0 1 180px', flexShrink: 0, boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
              <Search size={14} style={{ color: 'var(--text3)' }} />
              <input 
                type="text" 
                placeholder="Search employee..." 
                value={searchTerm}
                onChange={e => setSearchTerm(e.target.value)}
                style={{ border: 'none', outline: 'none', background: 'transparent', fontSize: '12.5px', color: 'var(--text)', width: '100%', fontFamily: 'inherit' }}
              />
            </div>
          )}

          {/* Branch Select */}
          {isHRAdmin && (
            <select value={filterBranch} onChange={e => setFilterBranch(e.target.value)} style={{ ...inputStyle, width: 'auto', minWidth: 115, flexShrink: 0, background: 'var(--bg2)', border: '1px solid rgba(226, 232, 240, 0.8)', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
              <option value="">All Branches</option>
              {branches.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
            </select>
          )}

          {/* Dept Select */}
          {isHRAdmin && (
            <select value={filterDept} onChange={e => setFilterDept(e.target.value)} style={{ ...inputStyle, width: 'auto', minWidth: 115, flexShrink: 0, background: 'var(--bg2)', border: '1px solid rgba(226, 232, 240, 0.8)', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
              <option value="">All Departments</option>
              {departments.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
          )}

          {/* Export Action Buttons (Available for Read-Only & Admins) */}
          {(isHRAdmin || user?.module_permissions?.hr?.can_read) && (
            <>
              <button 
                onClick={() => (tab === 'punches' ? handleExportPunchesSummary() : handleExport())} 
                className="btn" 
                style={{ 
                  background: 'var(--bg2)', 
                  border: '1px solid rgba(226, 232, 240, 0.8)', 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: 5, 
                  fontWeight: 700, 
                  fontSize: 11.5,
                  borderRadius: 8,
                  boxShadow: '0 1px 3px rgba(0,0,0,0.02)',
                  transition: 'all 0.2s',
                  flexShrink: 0,
                  padding: '5px 10px'
                }}
                onMouseEnter={e => { e.currentTarget.style.backgroundColor = 'var(--bg3)'; e.currentTarget.style.borderColor = 'var(--border)'; }}
                onMouseLeave={e => { e.currentTarget.style.backgroundColor = 'var(--bg2)'; e.currentTarget.style.borderColor = 'rgba(226, 232, 240, 0.8)'; }}
              >
                <Download size={12} style={{ color: '#16a34a' }} /> Export Summary
              </button>

              <button 
                onClick={() => (tab === 'punches' ? handleExportPunchesDetailed() : handleExportDetailed())} 
                className="btn" 
                style={{ 
                  background: 'var(--bg2)', 
                  border: '1px solid rgba(226, 232, 240, 0.8)', 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: 5, 
                  fontWeight: 700, 
                  fontSize: 11.5,
                  borderRadius: 8,
                  boxShadow: '0 1px 3px rgba(0,0,0,0.02)',
                  transition: 'all 0.2s',
                  flexShrink: 0,
                  padding: '5px 10px'
                }}
                onMouseEnter={e => { e.currentTarget.style.backgroundColor = 'var(--bg3)'; e.currentTarget.style.borderColor = 'var(--border)'; }}
                onMouseLeave={e => { e.currentTarget.style.backgroundColor = 'var(--bg2)'; e.currentTarget.style.borderColor = 'rgba(226, 232, 240, 0.8)'; }}
              >
                <Download size={12} style={{ color: '#3b82f6' }} /> Export In/Out Details
              </button>
            </>
          )}

          {/* HR Admin Only Actions */}
          {isHRAdmin && (
            <>

              <button 
                onClick={() => {
                  setImportOpen(true);
                  setSelectedFile(null);
                  setImportResults(null);
                }} 
                className="btn" 
                style={{ 
                  background: 'var(--bg2)', 
                  border: '1px solid rgba(226, 232, 240, 0.8)', 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: 5, 
                  fontWeight: 700, 
                  fontSize: 11.5,
                  borderRadius: 8,
                  boxShadow: '0 1px 3px rgba(0,0,0,0.02)',
                  transition: 'all 0.2s',
                  flexShrink: 0,
                  padding: '5px 10px'
                }}
                onMouseEnter={e => { e.currentTarget.style.backgroundColor = 'var(--bg3)'; e.currentTarget.style.borderColor = 'var(--border)'; }}
                onMouseLeave={e => { e.currentTarget.style.backgroundColor = 'var(--bg2)'; e.currentTarget.style.borderColor = 'rgba(226, 232, 240, 0.8)'; }}
              >
                <Upload size={12} style={{ color: 'var(--accent)' }} /> Import Attendance
              </button>

              <button 
                onClick={runViolationScan} 
                disabled={scanning} 
                className="btn" 
                style={{ 
                  background: 'var(--bg2)', 
                  border: '1px solid rgba(226, 232, 240, 0.8)', 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: 5, 
                  fontWeight: 700, 
                  fontSize: 11.5,
                  borderRadius: 8,
                  boxShadow: '0 1px 3px rgba(0,0,0,0.02)',
                  transition: 'all 0.2s',
                  flexShrink: 0,
                  padding: '5px 10px'
                }}
                onMouseEnter={e => { e.currentTarget.style.backgroundColor = 'var(--bg3)'; e.currentTarget.style.borderColor = 'var(--border)'; }}
                onMouseLeave={e => { e.currentTarget.style.backgroundColor = 'var(--bg2)'; e.currentTarget.style.borderColor = 'rgba(226, 232, 240, 0.8)'; }}
              >
                <AlertCircle size={12} color="#f59e0b" /> {scanning ? 'Scanning...' : 'Scan Violations'}
              </button>

              <button 
                onClick={recomputeRecords} 
                className="btn btn-primary" 
                style={{ 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: 5, 
                  fontWeight: 700, 
                  fontSize: 11.5,
                  borderRadius: 8,
                  boxShadow: '0 4px 10px rgba(25, 84, 2, 0.15)',
                  transition: 'all 0.2s',
                  flexShrink: 0,
                  padding: '5px 10px'
                }}
              >
                <RefreshCw size={12} /> Recompute Month
              </button>
            </>
          )}
        </div>

        {tab === 'grid' && (
          <>
            {/* Status Legend capsules shelf */}
        <div style={{ 
          display: 'flex', 
          gap: '10px', 
          marginBottom: '8px', 
          flexWrap: 'wrap', 
          background: 'rgba(255, 255, 255, 0.9)',
          backdropFilter: 'blur(8px)',
          border: '1px solid rgba(226, 232, 240, 0.8)', 
          borderRadius: '10px', 
          padding: '6px 12px',
          boxShadow: '0 2px 10px rgba(0,0,0,0.02)'
        }}>
          <span style={{ fontSize: '11px', fontWeight: '700', color: 'var(--text3)', display: 'flex', alignItems: 'center', marginRight: '2px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Status Legend:</span>
          {Object.entries(STATUS_CONFIG).map(([k, v]) => (
            <div key={k} style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11.5 }}>
              <div style={{ 
                width: 20, 
                height: 20, 
                background: v.bg, 
                border: `1px solid ${v.border}`,
                borderRadius: 5, 
                display: 'flex', 
                alignItems: 'center', 
                justifyContent: 'center', 
                color: v.color, 
                fontWeight: 700, 
                fontSize: v.label.length > 2 ? '7px' : '8.5px' 
              }}>{v.label}</div>
              <span style={{ color: 'var(--text2)', fontWeight: 500 }}>{v.full}</span>
            </div>
          ))}
          {/* Late indicator legend */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11.5 }}>
            <div style={{ position: 'relative', width: 20, height: 20, flexShrink: 0 }}>
              <div style={{
                width: 20, height: 20, background: '#f0fdf4',
                border: '1px solid #bbf7d0', borderRadius: 5,
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                color: '#166534', fontWeight: 600, fontSize: '9.5px'
              }}>P</div>
              <div style={{
                position: 'absolute', top: -4, right: -5,
                background: '#f59e0b', color: '#fff',
                borderRadius: 4, fontSize: '7px', fontWeight: 700,
                padding: '1px 3px', lineHeight: 1.25, pointerEvents: 'none'
              }}>L</div>
            </div>
            <span style={{ color: 'var(--text2)', fontWeight: 500 }}>Late</span>
          </div>
        </div>

        {loading ? (
          <div style={{ textAlign: 'center', padding: 40, color: 'var(--text3)', background: 'var(--bg2)', borderRadius: '12px', border: '1px solid rgba(226, 232, 240, 0.8)', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 10 }}>
            <div className="spinner" style={{ width: 24, height: 24 }}></div>
            <div>Loading attendance database...</div>
          </div>
        ) : (
          <div style={{ 
            background: 'var(--bg2)',
            borderRadius: '12px',
            border: '1px solid rgba(226, 232, 240, 0.8)',
            boxShadow: '0 4px 20px -2px rgba(0, 0, 0, 0.05)',
            overflow: 'hidden'
          }}>
            <div style={{ overflowX: 'auto' }}>
              <table style={{ borderCollapse: 'collapse', width: '100%', minWidth: '100%', fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
                <thead>
                  <tr style={{ background: 'rgba(248, 250, 252, 0.8)', borderBottom: '1px solid rgba(226, 232, 240, 0.8)' }}>
                    {/* Employee sticky header */}
                    <th style={{ 
                      padding: '6px 10px', 
                      textAlign: 'left', 
                      minWidth: 145, 
                      maxWidth: 165,
                      position: 'sticky', 
                      left: 0, 
                      background: '#f8fafc', 
                      borderRight: '1px solid rgba(226, 232, 240, 0.8)', 
                      fontWeight: 600, 
                      zIndex: 2,
                      fontSize: '11px',
                      textTransform: 'uppercase',
                      letterSpacing: '0.04em'
                    }}>
                      Employee
                    </th>
                    {/* Days column headers */}
                    {days.map(d => (
                      <th 
                        key={d.num} 
                        onMouseEnter={() => setHoveredCol(d.num)}
                        onMouseLeave={() => setHoveredCol(null)}
                        style={{ 
                          padding: '4px 1px', 
                          minWidth: 27, 
                          textAlign: 'center', 
                          fontWeight: 600, 
                          color: d.dayOfWeek === 'Sun' ? '#ef4444' : 'var(--text2)', 
                          background: hoveredCol === d.num ? 'rgba(25, 84, 2, 0.04)' : 'transparent',
                          transition: 'background-color 0.2s'
                        }}
                      >
                        <div style={{ fontSize: '9.5px', fontWeight: 500, textTransform: 'uppercase', opacity: 0.7, letterSpacing: '0.02em', lineHeight: 1.15 }}>{d.dayOfWeek}</div>
                        <div style={{ fontSize: '11.5px', fontWeight: 600, marginTop: '1px', lineHeight: 1.2, fontVariantNumeric: 'tabular-nums' }}>{d.num}</div>
                      </th>
                    ))}
                    {/* Summary columns sticky headers */}
                    <th style={{ padding: '6px 2px', textAlign: 'center', minWidth: 26, fontWeight: 600, fontSize: '10.5px', color: '#166534', borderLeft: '1px solid rgba(226, 232, 240, 0.8)' }}>P</th>
                    <th style={{ padding: '6px 2px', textAlign: 'center', minWidth: 26, fontWeight: 600, fontSize: '10.5px', color: '#991b1b' }}>A</th>
                    <th style={{ padding: '6px 2px', textAlign: 'center', minWidth: 26, fontWeight: 600, fontSize: '10.5px', color: '#3730a3' }}>L</th>
                    <th style={{ padding: '6px 2px', textAlign: 'center', minWidth: 26, fontWeight: 600, fontSize: '10.5px', color: '#b45309' }}>HOL</th>
                    <th style={{ padding: '6px 2px', textAlign: 'center', minWidth: 26, fontWeight: 600, fontSize: '10.5px', color: '#64748b' }}>WO</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredEmployees.length === 0 ? (
                    <tr>
                      <td colSpan={days.length + 6} style={{ textAlign: 'center', padding: '40px 20px', color: 'var(--text3)' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                          <Users size={32} style={{ opacity: 0.2 }} />
                          <span style={{ fontSize: 13, fontWeight: 500 }}>No employees match your search query</span>
                        </div>
                      </td>
                    </tr>
                  ) : filteredEmployees.map(emp => {
                    const empRecs = records[String(emp.id)] || {};
                    let pCount = 0, aCount = 0, lvCount = 0, holCount = 0, woCount = 0;
                    days.forEach(d => {
                      const s = getEffStatus(d, empRecs, emp);
                      const rec = empRecs[d.dayStr];
                      const hasPaidLeave = !!rec?.leave_request_id && rec?.is_paid !== false;
                      const isHalfLeave = rec?.is_half_day;

                      if (s === 'present' || s === 'late' || s === 'on_duty') pCount += 1;
                      else if (s === 'half_day') {
                        pCount += 0.5;
                        if (rec?.leave_request_id || hasPaidLeave || rec?.is_paid !== false) {
                          lvCount += 0.5;
                        } else {
                          aCount += 0.5;
                        }
                      }
                      else if (s === 'absent') aCount += 1;
                      else if (s === 'leave') {
                        if (rec?.is_paid === false) {
                          aCount += isHalfLeave ? 0.5 : 1.0;
                        } else {
                          lvCount += isHalfLeave ? 0.5 : 1.0;
                          if (isHalfLeave) { aCount += 0.5; }
                        }
                      }
                      else if (s === 'holiday') holCount += 1;
                      else if (s === 'weekly_off') woCount += 1;
                    });
                    
                    return (
                      <tr 
                        key={emp.id} 
                        style={{ borderBottom: '1px solid rgba(226, 232, 240, 0.8)', transition: 'background-color 0.15s' }}
                        onMouseEnter={e => e.currentTarget.style.backgroundColor = 'rgba(248, 250, 252, 0.4)'}
                        onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
                      >
                        {/* Employee Details Sticky Info cell */}
                        <td style={{ 
                          padding: '5px 10px', 
                          maxWidth: 165,
                          position: 'sticky', 
                          left: 0, 
                          background: 'var(--bg2)', 
                          borderRight: '1px solid rgba(226, 232, 240, 0.8)', 
                          fontWeight: 500, 
                          zIndex: 1,
                          boxShadow: '4px 0 8px -4px rgba(0, 0, 0, 0.05)'
                        }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                            {/* Name & ID */}
                            <div style={{ overflow: 'hidden' }}>
                              <div style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', fontSize: '12.5px', fontWeight: 500, lineHeight: 1.3, color: 'var(--text)' }}>{emp.name}</div>
                              <div style={{ fontSize: '10.5px', lineHeight: 1.25, color: 'var(--text3)', fontFamily: 'var(--font-mono)' }}>{emp.employee_id}</div>
                            </div>
                          </div>
                        </td>

                        {/* Status Days cells */}
                        {days.map(d => {
                          const rec = empRecs[d.dayStr];
                          const status = getEffStatus(d, empRecs, emp);
                          const cfg = status ? STATUS_CONFIG[status] : null;
                          const v = (violations[emp.id] || []).find(x => x.dayStr === d.dayStr);

                          // Ghost Punch / Missing Checkout Detection:
                          // If marked Present or Late, but has no checkout OR checkout is less than 60 mins from checkin.
                          let ghostPunch = false;
                          let ghostMins = null;
                          let isMissingCheckout = false;
                          if (rec && (status === 'present' || status === 'late')) {
                            if (rec.check_in) {
                              if (!rec.check_out) {
                                ghostPunch = true;
                                isMissingCheckout = true;
                              } else {
                                const inMs = new Date(rec.check_in).getTime();
                                const outMs = new Date(rec.check_out).getTime();
                                const diffMins = Math.round((outMs - inMs) / 60000);
                                if (diffMins >= 0 && diffMins < 60) {
                                  ghostPunch = true;
                                  ghostMins = diffMins;
                                }
                              }
                            }
                          }

                          // isLate: original DB is_late flag
                          const isLate = rec?.is_late === true;

                          const badgeTitle = ghostPunch
                            ? (isMissingCheckout 
                                ? `⚠ Suspicious Attendance — Missing check-out / Single punch!\nIn: ${new Date(rec.check_in).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'})}  Out: —\nMarked as ${cfg?.full} — Review required`
                                : `⚠ Suspicious Attendance — Only ${ghostMins} min in office!\nIn: ${new Date(rec.check_in).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'})}  Out: ${new Date(rec.check_out).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'})}\nMarked as ${cfg?.full} — Review required`)
                            : v ? v.label
                            : cfg ? `${cfg.full} (${d.num} ${MONTH_NAMES[month-1]})\nIn: ${rec?.check_in ? new Date(rec.check_in).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'}) : '—'}\nOut: ${rec?.check_out ? new Date(rec.check_out).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'}) : '—'}${isLate ? `\n⏱ Late by ${rec.late_minutes} min` : ''}`
                            : (isHRAdmin ? `Empty (${d.num} ${MONTH_NAMES[month-1]}) - Click to correct` : `Empty (${d.num} ${MONTH_NAMES[month-1]})`);

                          return (
                            <td 
                              key={d.num} 
                              onMouseEnter={() => setHoveredCol(d.num)}
                              onMouseLeave={() => setHoveredCol(null)}
                              style={{ 
                                padding: '2px 1px', 
                                textAlign: 'center', 
                                borderRight: '1px solid rgba(226, 232, 240, 0.5)', 
                                background: ghostPunch ? 'rgba(234, 179, 8, 0.06)' : v ? 'rgba(249, 115, 22, 0.05)' : (hoveredCol === d.num ? 'rgba(25, 84, 2, 0.03)' : 'transparent'),
                                transition: 'background-color 0.2s'
                              }}
                            >
                              <div style={{ position: 'relative', width: 24, margin: '0 auto' }}>
                                <div
                                  title={badgeTitle}
                                  onClick={() => isHRAdmin && openCorrect(emp, d)}
                                  style={{
                                    width: 24, height: 24, borderRadius: 6, cursor: isHRAdmin ? 'pointer' : 'default',
                                    background: cfg ? cfg.bg : 'rgba(241, 245, 249, 0.6)',
                                    color: cfg ? cfg.color : 'var(--text3)',
                                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                                    fontWeight: 600, fontSize: cfg?.label?.length > 2 ? '8.5px' : '10px', 
                                    transition: 'all 0.2s cubic-bezier(0.4, 0, 0.2, 1)',
                                    border: ghostPunch ? '2px solid #eab308' : v ? '2px solid #f97316' : isLate && status === 'present' ? '1px solid rgba(245,158,11,0.4)' : (cfg ? `1px solid ${cfg.border}` : '1px dashed rgba(203, 213, 224, 0.6)'),
                                    boxShadow: ghostPunch ? '0 0 0 2px rgba(234,179,8,0.18)' : isLate && status === 'present' ? '0 0 0 2px rgba(245,158,11,0.12)' : cfg ? '0 1px 2px rgba(0,0,0,0.02)' : 'none',
                                    boxSizing: 'border-box'
                                  }}
                                  onMouseEnter={e => {
                                    if (isHRAdmin) {
                                      e.currentTarget.style.transform = 'scale(1.08)';
                                      if (cfg) e.currentTarget.style.boxShadow = ghostPunch ? '0 0 0 3px rgba(234,179,8,0.25)' : '0 4px 6px rgba(0,0,0,0.05)';
                                    }
                                  }}
                                  onMouseLeave={e => {
                                    if (isHRAdmin) {
                                      e.currentTarget.style.transform = 'scale(1)';
                                      e.currentTarget.style.boxShadow = ghostPunch ? '0 0 0 2px rgba(234,179,8,0.18)' : isLate && status === 'present' ? '0 0 0 2px rgba(245,158,11,0.12)' : cfg ? '0 1px 2px rgba(0,0,0,0.02)' : 'none';
                                    }
                                  }}
                                >
                                  {cfg ? cfg.label : '·'}
                                </div>
                                {/* Late indicator — small amber 'L' tag in top-right corner of the P badge */}
                                {isLate && status === 'present' && (
                                  <div title={`Late by ${rec.late_minutes} min`} style={{
                                    position: 'absolute', top: -3, right: -4,
                                    background: '#f59e0b', color: '#fff',
                                    borderRadius: 4, fontSize: '7px', fontWeight: 700,
                                    padding: '0.5px 2.5px', lineHeight: 1.2,
                                    pointerEvents: 'none', zIndex: 1,
                                    boxShadow: '0 1px 3px rgba(0,0,0,0.2)',
                                    letterSpacing: '0.2px'
                                  }}>L</div>
                                )}
                              </div>
                            </td>
                          );
                        })}

                        {/* Summary metrics counts pills */}
                        <td style={{ textAlign: 'center', borderLeft: '1px solid rgba(226, 232, 240, 0.8)', padding: '2px' }}>
                          <div style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 22, height: 18, borderRadius: 4, background: '#f0fdf4', border: '1px solid #bbf7d0', color: '#166534', fontWeight: 600, fontSize: '11px', fontVariantNumeric: 'tabular-nums' }}>{pCount}</div>
                        </td>
                        <td style={{ textAlign: 'center', padding: '2px' }}>
                          <div style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 22, height: 18, borderRadius: 4, background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', fontWeight: 600, fontSize: '11px', fontVariantNumeric: 'tabular-nums' }}>{aCount}</div>
                        </td>
                        <td style={{ textAlign: 'center', padding: '2px' }}>
                          <div style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 22, height: 18, borderRadius: 4, background: '#eef2ff', border: '1px solid #c7d2fe', color: '#3730a3', fontWeight: 600, fontSize: '11px', fontVariantNumeric: 'tabular-nums' }}>{lvCount}</div>
                        </td>
                        <td style={{ textAlign: 'center', padding: '2px' }}>
                          <div style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 22, height: 18, borderRadius: 4, background: '#fffbeb', border: '1px solid #fde68a', color: '#b45309', fontWeight: 600, fontSize: '11px', fontVariantNumeric: 'tabular-nums' }}>{holCount}</div>
                        </td>
                        <td style={{ textAlign: 'center', padding: '2px' }}>
                          <div style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 22, height: 18, borderRadius: 4, background: '#f8fafc', border: '1px solid #e2e8f0', color: '#64748b', fontWeight: 600, fontSize: '11px', fontVariantNumeric: 'tabular-nums' }}>{woCount}</div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </>
    )}

        {tab === 'punches' && (
          loading ? (
            <div style={{ textAlign: 'center', padding: 40, color: 'var(--text3)', background: 'var(--bg2)', borderRadius: '12px', border: '1px solid rgba(226, 232, 240, 0.8)', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 10 }}>
              <div className="spinner" style={{ width: 24, height: 24 }}></div>
              <div>Loading punch records...</div>
            </div>
          ) : (
            <div style={{ 
              background: 'var(--bg2)',
              borderRadius: '12px',
              border: '1px solid rgba(226, 232, 240, 0.8)',
              boxShadow: '0 4px 20px -2px rgba(0, 0, 0, 0.05)',
              overflow: 'hidden',
              padding: '10px 14px 14px'
            }}>
              <h3 style={{ margin: '0 0 10px 0', fontSize: 14.5, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 8 }}>
                📋 Raw Punch History
                <span style={{ fontSize: 12, fontWeight: 500, color: 'var(--text3)', background: 'var(--bg3)', padding: '2px 8px', borderRadius: 99, fontVariantNumeric: 'tabular-nums' }}>
                  {filteredPunches.length} records
                </span>
              </h3>
              
              <div style={{ overflowX: 'auto' }}>
                <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: 13, textAlign: 'left', fontVariantNumeric: 'tabular-nums' }}>
                  <thead>
                    <tr style={{ borderBottom: '2px solid var(--border)', color: 'var(--text2)', fontWeight: 600 }}>
                      <th style={{ padding: '8px 12px' }}>Employee</th>
                      <th style={{ padding: '8px 12px' }}>Punch Time</th>
                      <th style={{ padding: '8px 12px' }}>Source / Device</th>
                      <th style={{ padding: '8px 12px' }}>Location Details</th>
                      <th style={{ padding: '8px 12px', textAlign: 'center' }}>Selfie</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredPunches.length === 0 ? (
                      <tr>
                        <td colSpan={5} style={{ textAlign: 'center', padding: '30px 20px', color: 'var(--text3)' }}>
                          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                            <AlertCircle size={32} style={{ opacity: 0.3 }} />
                            <span>No raw punches found for this period</span>
                          </div>
                        </td>
                      </tr>
                    ) : filteredPunches.map(p => {
                      const punchDate = new Date(p.punch_time);
                      const isMobile = p.source === 'mobile';
                      
                      return (
                        <tr 
                          key={p.id} 
                          style={{ borderBottom: '1px solid var(--border)', transition: 'background-color 0.2s' }}
                          onMouseEnter={e => e.currentTarget.style.backgroundColor = 'rgba(248, 250, 252, 0.4)'}
                          onMouseLeave={e => e.currentTarget.style.backgroundColor = 'transparent'}
                        >
                          <td style={{ padding: '8px 12px' }}>
                            <div style={{ fontWeight: 500, color: 'var(--text)' }}>{p.employee_name}</div>
                            <div style={{ fontSize: 11, color: 'var(--text3)', fontFamily: 'var(--font-mono)', marginTop: 1 }}>{p.employee_code}</div>
                          </td>
                          <td style={{ padding: '8px 12px', color: 'var(--text2)', fontVariantNumeric: 'tabular-nums' }}>
                            <div style={{ fontWeight: 500 }}>
                              {punchDate.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' })}
                            </div>
                            <div style={{ fontSize: 11, color: 'var(--text3)', marginTop: 1 }}>
                              {punchDate.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                            </div>
                          </td>
                          <td style={{ padding: '8px 12px' }}>
                            <span style={{ 
                              display: 'inline-flex', 
                              alignItems: 'center', 
                              gap: 6, 
                              fontSize: 11, 
                              fontWeight: 600, 
                              padding: '3px 9px', 
                              borderRadius: 99,
                              textTransform: 'uppercase',
                              background: isMobile ? 'rgba(99, 102, 241, 0.1)' : 'rgba(16, 185, 129, 0.1)',
                              color: isMobile ? '#4f46e5' : '#059669',
                              border: isMobile ? '1px solid rgba(99, 102, 241, 0.2)' : '1px solid rgba(16, 185, 129, 0.2)'
                            }}>
                              {isMobile ? '📱 Mobile' : '📟 Biometric'}
                            </span>
                          </td>
                          <td style={{ padding: '8px 12px', color: 'var(--text2)', maxWidth: 280, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {isMobile ? (
                              p.location_name ? (
                                (() => {
                                  const isOffice = branches.some(b => b.name === p.location_name);
                                  return isOffice ? (
                                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                      <span style={{ 
                                        display: 'inline-flex', 
                                        alignItems: 'center', 
                                        gap: 4, 
                                        fontSize: 11, 
                                        fontWeight: 600, 
                                        padding: '3px 8px', 
                                        borderRadius: 6, 
                                        background: 'rgba(16, 185, 129, 0.1)', 
                                        color: '#10b981',
                                        border: '1px solid rgba(16, 185, 129, 0.2)'
                                      }}>
                                        <Building2 size={12} /> {p.location_name}
                                      </span>
                                    </div>
                                  ) : (
                                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                      <MapPin size={14} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                                      <span title={p.location_name}>{p.location_name}</span>
                                    </div>
                                  );
                                })()
                              ) : (
                                <span style={{ color: 'var(--text3)', fontSize: 12 }}>GPS Coordinates Available</span>
                              )
                            ) : (
                              <span style={{ color: 'var(--text3)', fontSize: 12 }}>Biometric Terminal</span>
                            )}
                            {isMobile && (p.latitude && p.longitude) && (
                              <div style={{ fontSize: 10, color: 'var(--text3)', marginTop: 1, paddingLeft: 20 }}>
                                Lat: {p.latitude.toFixed(5)}, Lon: {p.longitude.toFixed(5)}
                              </div>
                            )}
                          </td>
                          <td style={{ padding: '8px 12px', textAlign: 'center' }}>
                            {isMobile && p.photo_url ? (
                              <button 
                                onClick={() => setSelectedSelfie({
                                  photo_url: p.photo_url,
                                  name: p.employee_name,
                                  code: p.employee_code,
                                  time: punchDate.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) + ' ' + punchDate.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })
                                })}
                                className="btn"
                                style={{ 
                                  padding: '4px 10px', 
                                  fontSize: 11.5, 
                                  fontWeight: 600, 
                                  background: 'rgba(99, 102, 241, 0.06)', 
                                  color: '#4f46e5', 
                                  border: '1px solid rgba(99, 102, 241, 0.25)',
                                  borderRadius: 8,
                                  cursor: 'pointer',
                                  transition: 'all 0.15s',
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 5
                                }}
                                onMouseEnter={e => { e.currentTarget.style.background = 'rgba(99, 102, 241, 0.12)'; }}
                                onMouseLeave={e => { e.currentTarget.style.background = 'rgba(99, 102, 241, 0.06)'; }}
                              >
                                <Camera size={13} /> View Selfie
                              </button>
                            ) : (
                              <span style={{ color: 'var(--text3)' }}>—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )
        )}
      </div>

      {/* Correction Modal */}
      {correcting && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(15, 23, 42, 0.35)', backdropFilter: 'blur(4px)', zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center', transition: 'all 0.3s' }}>
          <div style={{ background: 'var(--bg2)', borderRadius: 14, padding: 20, width: 440, maxWidth: '95vw', border: '1px solid rgba(226, 232, 240, 0.8)', boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 10px 10px -5px rgba(0, 0, 0, 0.04)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
              <div style={{ width: 34, height: 34, borderRadius: '50%', background: 'rgba(25, 84, 2, 0.1)', color: 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                <Calendar size={16} />
              </div>
              <div>
                <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700 }}>Correct Attendance</h3>
                <p style={{ margin: 0, color: 'var(--text3)', fontSize: 12 }}>{correcting.emp.name} — {correcting.day.dayStr}</p>
              </div>
            </div>
            
            <div style={{ height: '1px', background: 'rgba(226, 232, 240, 0.8)', margin: '12px 0' }} />

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div>
                <label style={{ fontSize: 11, fontWeight: 600, color: 'var(--text2)', marginBottom: 4, display: 'block', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Status</label>
                <select value={correctForm.status} onChange={e => setCorrectForm({ ...correctForm, status: e.target.value })} style={{ ...inputStyle, background: 'var(--bg3)', border: '1px solid var(--border)' }}>
                  {Object.entries(STATUS_CONFIG).map(([k, v]) => <option key={k} value={k}>{v.full}</option>)}
                </select>
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 600, color: 'var(--text2)', marginBottom: 4, display: 'block', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Check In</label>
                <input type="datetime-local" value={correctForm.check_in} onChange={e => setCorrectForm({ ...correctForm, check_in: e.target.value })} style={{ ...inputStyle, background: 'var(--bg3)', border: '1px solid var(--border)' }} />
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 600, color: 'var(--text2)', marginBottom: 4, display: 'block', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Check Out</label>
                <input type="datetime-local" value={correctForm.check_out} onChange={e => setCorrectForm({ ...correctForm, check_out: e.target.value })} style={{ ...inputStyle, background: 'var(--bg3)', border: '1px solid var(--border)' }} />
              </div>
              <div>
                <label style={{ fontSize: 11, fontWeight: 600, color: 'var(--text2)', marginBottom: 4, display: 'block', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Reason for Correction *</label>
                <textarea value={correctForm.correction_reason} onChange={e => setCorrectForm({ ...correctForm, correction_reason: e.target.value })} style={{ ...inputStyle, minHeight: 60, resize: 'vertical', background: 'var(--bg3)', border: '1px solid var(--border)' }} placeholder="e.g. Card not swiped / Forgot to punch..." />
              </div>

              {/* Raw Punches reference */}
              <div style={{ background: 'var(--bg3)', padding: 10, borderRadius: 10, border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontSize: 10, fontWeight: 700, color: 'var(--text2)', textTransform: 'uppercase', letterSpacing: '0.5px' }}>Raw Punch Logs</span>
                  {dayPunches.length > 0 && (
                    <button 
                      onClick={handleAutofillPunches}
                      style={{
                        background: 'var(--accent)',
                        color: '#fff',
                        border: 'none',
                        borderRadius: 6,
                        padding: '3px 8px',
                        fontSize: 10,
                        fontWeight: 700,
                        cursor: 'pointer',
                        display: 'flex',
                        alignItems: 'center',
                        gap: 4
                      }}
                    >
                      ⚡ Autofill Times
                    </button>
                  )}
                </div>
                {loadingPunches ? (
                  <span style={{ fontSize: 11, color: 'var(--text3)' }}>Loading punches...</span>
                ) : dayPunches.length === 0 ? (
                  <span style={{ fontSize: 11, color: 'var(--text3)', fontStyle: 'italic' }}>No raw punches found for this day</span>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 80, overflowY: 'auto' }}>
                    {dayPunches.map((p, idx) => {
                      const pTime = new Date(p.punch_time.replace(' ', 'T')).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
                      return (
                        <div key={p.id} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--text)' }}>
                          <span>Punch #{idx + 1}: <strong>{pTime}</strong></span>
                          <span style={{ color: 'var(--text3)', fontSize: 10 }}>({p.source} - {p.location_name || 'No Location'})</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>

            <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
              <button disabled={savingCorrection} onClick={() => setCorrecting(null)} className="btn" style={{ flex: 1, background: 'var(--bg3)', border: 'none', borderRadius: 8, fontWeight: 600 }}>Cancel</button>
              {existingRecord?.corrected_by && (
                <button disabled={savingCorrection} onClick={handleRecalculateAuto} className="btn" style={{ flex: 1, background: '#fee2e2', color: '#dc2626', border: 'none', borderRadius: 8, fontWeight: 600 }}>Reset to Auto</button>
              )}
              <button disabled={savingCorrection} onClick={saveCorrection} className="btn btn-primary" style={{ flex: 1, borderRadius: 8, fontWeight: 600, boxShadow: '0 4px 10px rgba(25, 84, 2, 0.15)', opacity: savingCorrection ? 0.7 : 1 }}>
                {savingCorrection ? 'Saving...' : 'Save Changes'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Bulk Import Modal */}
      {importOpen && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(15, 23, 42, 0.35)', backdropFilter: 'blur(4px)', zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center', transition: 'all 0.3s' }}>
          <div style={{ background: 'var(--bg2)', borderRadius: 14, padding: 20, width: 550, maxWidth: '95vw', border: '1px solid rgba(226, 232, 240, 0.8)', boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 10px 10px -5px rgba(0, 0, 0, 0.04)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
              <div style={{ width: 34, height: 34, borderRadius: '50%', background: 'rgba(25, 84, 2, 0.1)', color: 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                <Upload size={16} />
              </div>
              <div>
                <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700 }}>Import Attendance Sheets</h3>
                <p style={{ margin: 0, color: 'var(--text3)', fontSize: 12 }}>Bulk record attendance for remote branches and historical logs</p>
              </div>
            </div>
            
            <div style={{ height: '1px', background: 'rgba(226, 232, 240, 0.8)', margin: '12px 0' }} />

            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              {/* Step 1: Download pre-populated template */}
              <div style={{ background: 'rgba(25, 84, 2, 0.03)', border: '1px dashed rgba(25, 84, 2, 0.15)', borderRadius: 12, padding: 14 }}>
                <h4 style={{ margin: '0 0 6px 0', fontSize: 13, fontWeight: 700, color: 'var(--text)' }}>Step 1: Download Attendance Template</h4>
                <p style={{ margin: '0 0 10px 0', fontSize: 12, color: 'var(--text2)' }}>
                  Get an Excel sheet pre-populated with all your active employees' IDs and names.
                </p>
                <button 
                  onClick={downloadTemplate} 
                  className="btn"
                  style={{
                    background: 'var(--accent)',
                    color: 'white',
                    border: 'none',
                    borderRadius: 8,
                    padding: '8px 14px',
                    fontSize: 12,
                    fontWeight: 600,
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    cursor: 'pointer',
                    boxShadow: '0 2px 4px rgba(25, 84, 2, 0.1)'
                  }}
                >
                  <Download size={14} /> Download Template
                </button>
              </div>

              {/* Step 2: Upload Excel File */}
              <div>
                <h4 style={{ margin: '0 0 6px 0', fontSize: 13, fontWeight: 700, color: 'var(--text)' }}>Step 2: Upload Filled Template</h4>
                <p style={{ margin: '0 0 10px 0', fontSize: 12, color: 'var(--text2)' }}>
                  Upload the Excel file with completed date, status, check-in, and check-out times.
                </p>
                
                <div style={{
                  border: '2px dashed var(--border)',
                  borderRadius: 12,
                  padding: '20px 10px',
                  textAlign: 'center',
                  background: 'var(--bg3)',
                  cursor: 'pointer',
                  position: 'relative'
                }}>
                  <input 
                    type="file" 
                    accept=".xlsx, .xls"
                    onChange={e => setSelectedFile(e.target.files[0])}
                    style={{
                      position: 'absolute',
                      inset: 0,
                      opacity: 0,
                      cursor: 'pointer'
                    }}
                  />
                  <Upload size={24} style={{ color: 'var(--text3)', marginBottom: 8, opacity: 0.7 }} />
                  {selectedFile ? (
                    <div>
                      <p style={{ margin: 0, fontSize: 13, fontWeight: 600, color: 'var(--accent)' }}>{selectedFile.name}</p>
                      <p style={{ margin: '4px 0 0 0', fontSize: 11, color: 'var(--text3)' }}>{(selectedFile.size / 1024).toFixed(1)} KB - Click or drag to replace</p>
                    </div>
                  ) : (
                    <div>
                      <p style={{ margin: 0, fontSize: 12, fontWeight: 500, color: 'var(--text2)' }}>Click to select or drag & drop Excel sheet</p>
                      <p style={{ margin: '4px 0 0 0', fontSize: 11, color: 'var(--text3)' }}>Supports .xlsx or .xls</p>
                    </div>
                  )}
                </div>
              </div>

              {/* Step 3: Results Display */}
              {importResults && (
                <div style={{ 
                  background: 'var(--bg3)', 
                  border: `1px solid ${importResults.errors?.length > 0 ? 'rgba(239, 68, 68, 0.2)' : 'rgba(34, 197, 94, 0.2)'}`, 
                  borderRadius: 12, 
                  padding: 14,
                  maxHeight: 180,
                  overflowY: 'auto'
                }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                    <Check size={14} color="#16a34a" />
                    <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text)' }}>
                      Successfully Imported: {importResults.imported} records
                    </span>
                  </div>
                  
                  {importResults.errors && importResults.errors.length > 0 && (
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6, color: '#dc2626' }}>
                        <AlertCircle size={14} />
                        <span style={{ fontSize: 12, fontWeight: 700 }}>Errors ({importResults.errors.length}):</span>
                      </div>
                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: 11, color: '#dc2626', display: 'flex', flexDirection: 'column', gap: 4 }}>
                        {importResults.errors.map((err, idx) => (
                          <li key={idx}>{err}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div style={{ display: 'flex', gap: 10, marginTop: 24 }}>
              <button 
                onClick={() => {
                  setImportOpen(false);
                  setSelectedFile(null);
                  setImportResults(null);
                }} 
                className="btn" 
                style={{ flex: 1, background: 'var(--bg3)', border: 'none', borderRadius: 8, fontWeight: 600 }}
              >
                Close
              </button>
              <button 
                onClick={handleUpload} 
                disabled={uploading || !selectedFile}
                className="btn btn-primary" 
                style={{ 
                  flex: 1, 
                  borderRadius: 8, 
                  fontWeight: 600, 
                  boxShadow: '0 4px 10px rgba(25, 84, 2, 0.15)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6
                }}
              >
                {uploading ? 'Uploading...' : 'Upload & Import'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Selfie Modal Viewer */}
      {selectedSelfie && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(15, 23, 42, 0.4)', backdropFilter: 'blur(6px)', zIndex: 11000, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
          <div style={{ background: 'var(--bg2)', borderRadius: 20, overflow: 'hidden', width: '100%', maxWidth: 400, boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)', border: '1px solid rgba(226, 232, 240, 0.8)' }}>
            {/* Header */}
            <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', background: 'var(--bg3)' }}>
              <div>
                <h4 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--text)' }}>Selfie Verification</h4>
                <div style={{ fontSize: 11, color: 'var(--text3)', marginTop: 2 }}>{selectedSelfie.name} ({selectedSelfie.code})</div>
              </div>
              <button onClick={() => setSelectedSelfie(null)} style={{ background: 'var(--bg2)', border: '1px solid var(--border)', borderRadius: 8, padding: 6, cursor: 'pointer', color: 'var(--text2)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                <X size={15} />
              </button>
            </div>
            {/* Body (Photo) */}
            <div style={{ padding: 20, textAlign: 'center', background: '#090d16' }}>
              <img 
                src={selectedSelfie.photo_url} 
                alt="Selfie captured at check-in" 
                style={{ width: '100%', borderRadius: 12, display: 'block', margin: '0 auto', boxShadow: '0 4px 12px rgba(0,0,0,0.5)', transform: 'scaleX(-1)' }} 
              />
            </div>
            {/* Footer */}
            <div style={{ padding: '12px 20px', background: 'var(--bg3)', borderTop: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div style={{ fontSize: 11, color: 'var(--text2)', fontWeight: 600 }}>Captured: {selectedSelfie.time}</div>
              <button 
                onClick={() => setSelectedSelfie(null)} 
                className="btn btn-primary" 
                style={{ padding: '6px 16px', fontSize: 13, borderRadius: 8, fontWeight: 600, cursor: 'pointer' }}
              >
                Close Preview
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Ghost punch animation */}
      <style>{`
        @keyframes ghost-pulse {
          0%, 100% { box-shadow: 0 0 0 0 rgba(234,179,8,0.5), 0 1px 4px rgba(234,179,8,0.5); }
          50% { box-shadow: 0 0 0 4px rgba(234,179,8,0), 0 1px 4px rgba(234,179,8,0.5); }
        }
      `}</style>
    </Layout>
  );
}
