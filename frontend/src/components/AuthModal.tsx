import { FormEvent, useState } from 'react';
import { Lock } from 'lucide-react';

interface AuthModalProps {
  isOpen: boolean;
  onSubmit: (username: string, password: string) => void;
  onClose?: () => void;
}

export function AuthModal({ isOpen, onSubmit, onClose }: AuthModalProps) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');

  if (!isOpen) return null;

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('Username and password are required.');
      return;
    }
    setError('');
    onSubmit(username.trim(), password);
    setPassword('');
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4">
      <div className="w-full max-w-sm rounded-lg border border-[#E5E7EB] bg-white p-5 shadow-lg">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md border border-[#E5E7EB] bg-[#F7F8FA] text-[#111827]">
            <Lock className="h-4 w-4" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-[#111827]">
              Admin Authentication
            </h2>
            <p className="text-xs text-[#6B7280]">
              Enter ADMIN_UI credentials for Web Admin API
            </p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3">
          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Username
            </label>
            <input
              type="text"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="ADMIN_UI_USER"
              className="mt-1 w-full rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Password
            </label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="ADMIN_UI_PASSWORD"
              className="mt-1 w-full rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          {error && <p className="text-xs text-red-600">{error}</p>}

          <div className="flex justify-end gap-2 pt-1">
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                className="rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-xs font-medium text-[#6B7280] hover:bg-[#F7F8FA]"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              className="rounded-md bg-[#111827] px-3.5 py-1.5 text-xs font-medium text-white hover:bg-black"
            >
              Sign in
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
