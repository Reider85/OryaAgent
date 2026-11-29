'use client';

import { useState } from 'react';

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

interface ExperimentFeedbackProps {
  sessionId: string;
}

export function ExperimentFeedback({ sessionId }: ExperimentFeedbackProps) {
  const [status, setStatus] = useState<'idle' | 'sent' | 'error'>('idle');

  const send = async (rating: -1 | 1) => {
    setStatus('idle');
    try {
      const response = await fetch(
        `${API_URL}/sessions/${encodeURIComponent(sessionId)}/experiment/feedback`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ rating }),
        },
      );
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setStatus('sent');
    } catch {
      setStatus('error');
    }
  };

  return (
    <div className="flex items-center gap-2 px-4 py-2 text-sm text-gray-600 border-t">
      <span>Was this response helpful?</span>
      <button
        onClick={() => void send(1)}
        className="px-2 py-1 rounded border hover:bg-green-50"
        aria-label="Thumbs up"
      >
        +1
      </button>
      <button
        onClick={() => void send(-1)}
        className="px-2 py-1 rounded border hover:bg-red-50"
        aria-label="Thumbs down"
      >
        -1
      </button>
      {status === 'sent' && <span className="text-green-700">Thanks!</span>}
      {status === 'error' && (
        <span className="text-amber-700">Feedback unavailable</span>
      )}
    </div>
  );
}

export default ExperimentFeedback;
