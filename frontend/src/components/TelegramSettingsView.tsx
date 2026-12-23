import { FormEvent, useCallback, useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, Save, Send, ShieldCheck } from 'lucide-react';
import {
  getTelegramSettings,
  sendTelegramTest,
  updateTelegramSettings,
} from '../api/client';
import type { TelegramTestResult } from '../types/api';

const AVAILABLE_EVENTS = ['APPROVED', 'ESCALATED', 'BLOCKED'] as const;

export function TelegramSettingsView() {
  const [enabled, setEnabled] = useState(false);
  const [chatId, setChatId] = useState('');
  const [events, setEvents] = useState<string[]>(['APPROVED', 'ESCALATED', 'BLOCKED']);
  const [botTokenStatus, setBotTokenStatus] = useState('unknown');

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [testResult, setTestResult] = useState<TelegramTestResult | null>(null);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await getTelegramSettings();
      setEnabled(data.enabled);
      setChatId(data.chat_id);
      setEvents(data.events);
      setBotTokenStatus(data.bot_token_status);
    } catch (err) {
      setError((err as Error).message || 'Failed to load Telegram settings.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  const toggleEvent = (eventName: string) => {
    setEvents((prev) =>
      prev.includes(eventName)
        ? prev.filter((item) => item !== eventName)
        : [...prev, eventName],
    );
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    setNotice('');
    setSaving(true);
    try {
      const updated = await updateTelegramSettings({
        enabled,
        chat_id: chatId.trim(),
        events,
      });
      setEnabled(updated.enabled);
      setChatId(updated.chat_id);
      setEvents(updated.events);
      setBotTokenStatus(updated.bot_token_status);
      setNotice('Telegram settings saved.');
    } catch (err) {
      setError((err as Error).message || 'Failed to save Telegram settings.');
    } finally {
      setSaving(false);
    }
  };

  const handleSendTest = async () => {
    setError('');
    setTestResult(null);
    setTesting(true);
    try {
      const result = await sendTelegramTest();
      setTestResult(result);
    } catch (err) {
      setError((err as Error).message || 'Failed to send test message.');
    } finally {
      setTesting(false);
    }
  };

  const tokenConfigured =
    botTokenStatus.toLowerCase().includes('configured') &&
    !botTokenStatus.toLowerCase().includes('not');

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      <header className="flex items-center justify-between border-b border-[#E5E7EB] bg-white px-6 py-3.5">
        <div>
          <h1 className="text-base font-semibold text-[#111827]">
            Telegram Settings
          </h1>
          <p className="text-xs text-[#6B7280]">
            Configure non-secret notification routing for workflow events
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadSettings()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA]"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          <span>Refresh</span>
        </button>
      </header>

      <div className="max-w-2xl space-y-5 p-6">
        {error && (
          <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-700">
            {notice}
          </div>
        )}

        <form
          onSubmit={handleSave}
          className="space-y-5 rounded-lg border border-[#E5E7EB] bg-white p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E5E7EB] pb-4">
            <div>
              <div className="text-sm font-medium text-[#111827]">
                Enable Telegram Notifications
              </div>
              <div className="text-xs text-[#6B7280]">
                Dispatch alerts when tasks transition to selected states
              </div>
            </div>

            <button
              type="button"
              role="switch"
              aria-checked={enabled}
              onClick={() => setEnabled((v) => !v)}
              className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border transition-colors ${
                enabled
                  ? 'border-emerald-600 bg-emerald-500'
                  : 'border-gray-300 bg-gray-200'
              }`}
            >
              <span
                className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                  enabled ? 'translate-x-5' : 'translate-x-0.5'
                }`}
              />
            </button>
          </div>

          <div>
            <div className="flex items-center justify-between">
              <label className="block text-xs font-medium text-[#111827]">
                Bot Token Status
              </label>
              <span
                className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium ${
                  tokenConfigured
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                    : 'border-amber-200 bg-amber-50 text-amber-700'
                }`}
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                <span>
                  {tokenConfigured
                    ? 'Token: Configured in env'
                    : `Token: ${botTokenStatus}`}
                </span>
              </span>
            </div>
            <p className="mt-1 text-[11px] text-[#6B7280]">
              Bot tokens are read strictly from server environment variables and
              never stored or accepted via the UI.
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Chat ID
            </label>
            <input
              type="text"
              value={chatId}
              onChange={(e) => setChatId(e.target.value)}
              placeholder="-1001234567890"
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Subscribed Events
            </label>
            <div className="mt-2 space-y-2">
              {AVAILABLE_EVENTS.map((eventName) => (
                <label
                  key={eventName}
                  className="flex items-center gap-2.5 rounded-md border border-[#E5E7EB] bg-[#F7F8FA] px-3 py-2 text-xs font-medium text-[#111827]"
                >
                  <input
                    type="checkbox"
                    checked={events.includes(eventName)}
                    onChange={() => toggleEvent(eventName)}
                    className="h-3.5 w-3.5 rounded border-[#E5E7EB]"
                  />
                  <span>{eventName}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#E5E7EB] pt-4">
            <button
              type="button"
              disabled={testing}
              onClick={() => void handleSendTest()}
              className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
              <span>{testing ? 'Sending...' : 'Send Test Message'}</span>
            </button>

            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded-md bg-[#111827] px-3.5 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" />
              <span>{saving ? 'Saving...' : 'Save Settings'}</span>
            </button>
          </div>
        </form>

        {testResult && (
          <div
            className={`flex items-start gap-2.5 rounded-md border px-4 py-3 text-xs ${
              testResult.sent
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-red-200 bg-red-50 text-red-800'
            }`}
          >
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
            <div>
              <div className="font-semibold">
                {testResult.sent
                  ? 'Test message sent successfully.'
                  : 'Test message failed.'}
              </div>
              {testResult.error && (
                <div className="mt-0.5 font-mono">{testResult.error}</div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
