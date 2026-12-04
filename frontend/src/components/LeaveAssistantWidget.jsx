import { useState, useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { Bot } from 'lucide-react';
import api from '../utils/api';
import LeaveAssistantPanel from './LeaveAssistantPanel';

export default function LeaveAssistantWidget() {
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [nudgeCount, setNudgeCount] = useState(0);
  const [allowed, setAllowed] = useState(true);

  useEffect(() => {
    api
      .get('/hr/leave-assistant/config')
      .then((res) => {
        setAllowed(!!res.data?.can_read);
        setNudgeCount(res.data?.open_nudges_count || 0);
      })
      .catch(() => setAllowed(false));
  }, [location.pathname]);

  useEffect(() => {
    function onKeyDown(e) {
      if (e.key === 'Escape' && open) setOpen(false);
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open]);

  if (!allowed || location.pathname === '/hr/leave-assistant') {
    return null;
  }

  return (
    <>
      {/* Bottom-Center Floating Launcher Pill (Mobile & Laptop) */}
      {!open && (
        <button
          onClick={() => setOpen(true)}
          aria-label="Open Leave AI Assistant"
          style={{
            position: 'fixed',
            bottom: 'max(16px, env(safe-area-inset-bottom))',
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: 900,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '10px 18px',
            borderRadius: 999,
            border: 'none',
            background: 'var(--accent)',
            color: '#fff',
            fontWeight: 700,
            fontSize: 13.5,
            boxShadow: '0 8px 24px rgba(0,0,0,0.22)',
            cursor: 'pointer',
            transition: 'transform 0.2s cubic-bezier(0.22, 1, 0.36, 1)',
          }}
        >
          <Bot size={18} />
          <span>Leave AI</span>
          {nudgeCount > 0 && (
            <span
              style={{
                background: '#ef4444',
                color: '#fff',
                borderRadius: 99,
                padding: '1px 6px',
                fontSize: 11,
                fontWeight: 800,
              }}
            >
              {nudgeCount}
            </span>
          )}
        </button>
      )}

      {/* Smooth Full-Screen AI Assistant Overlay */}
      {open && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 9999,
            background: 'var(--bg)',
            animation: 'leaveAiSlideUp 0.24s cubic-bezier(0.22, 1, 0.36, 1)',
          }}
        >
          <style>{`
            @keyframes leaveAiSlideUp {
              from { opacity: 0; transform: translateY(24px) scale(0.985); }
              to { opacity: 1; transform: translateY(0) scale(1); }
            }
          `}</style>
          <LeaveAssistantPanel isFullscreen onClose={() => setOpen(false)} />
        </div>
      )}
    </>
  );
}
