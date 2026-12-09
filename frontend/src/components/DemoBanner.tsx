import { useState } from 'react';
import { useDemo } from '../hooks';
import { Icon } from './Icon';

const KEY = 'fp_demo_bar';

/** A slim notice on the public demo. Dismissing it lasts for the browser session only. */
export function DemoBanner() {
  const demo = useDemo();
  const [hidden, setHidden] = useState(() => {
    try {
      return sessionStorage.getItem(KEY) === 'hidden';
    } catch {
      return false;
    }
  });
  if (!demo?.enabled || hidden) return null;

  const close = () => {
    setHidden(true);
    try {
      sessionStorage.setItem(KEY, 'hidden');
    } catch {
      /* storage blocked: the banner simply comes back next visit */
    }
  };

  return (
    <div className="demo-bar" role="note">
      <Icon name="info" size={16} />
      <p className="demo-bar__text">
        <strong>Public demo.</strong> Everyone shares this workspace and it is wiped every {demo.reset_hours} hours, so please don’t upload real or confidential documents.
      </p>
      <button type="button" className="btn btn--quiet btn--sm" onClick={close} aria-label="Dismiss this notice">
        <Icon name="x" size={14} />
      </button>
    </div>
  );
}
