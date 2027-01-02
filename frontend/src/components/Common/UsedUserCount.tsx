import { useEffect, useState } from 'react';
import { getModuleStatsOverview } from '../../api/stats';
import './usedUserCount.css';

type UsedUserCountVariant = 'home' | 'history';

export function UsedUserCount({ variant = 'home' }: { variant?: UsedUserCountVariant }) {
  const [userCount, setUserCount] = useState<number | null>(null);

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      try {
        const stats = await getModuleStatsOverview();
        if (active) setUserCount(stats.totals.actual_user_count);
      } catch {
        if (active) setUserCount(null);
      }
    };

    void refresh();
    window.addEventListener('focus', refresh);
    return () => {
      active = false;
      window.removeEventListener('focus', refresh);
    };
  }, []);

  return (
    <div className={`used-user-count used-user-count--${variant}`} aria-live="polite">
      <span className="used-user-count-logo">
        <img src={`${import.meta.env.BASE_URL}jtyh.png`} alt="" draggable={false} />
      </span>
      <span className="used-user-count-copy">
        <span className="used-user-count-label">最新用户：</span>
        <span className="used-user-count-value">
          <strong>
            {userCount === null ? '--' : userCount.toLocaleString('en-US')}
          </strong>
          <span>人</span>
        </span>
      </span>
    </div>
  );
}
