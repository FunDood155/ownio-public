import { Link } from "react-router-dom";
export const symbol =
  "M6 174Q0 158 0 135V119C0 56 55 0 116 0H157Q213 0 248 47L199 95C168 42 90 48 69 111ZM14 193L67 141C79 221 215 221 205 115L258 62Q273 88 273 124V138C273 204 217 258 158 258H115Q50 258 14 193Z";
export function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <svg
      aria-hidden="true"
      viewBox={compact ? "0 0 273 258" : "0 0 1007 258"}
      fill="currentColor"
    >
      <path d={symbol} />
      {!compact && (
        <g fillRule="evenodd">
          <path d="M324 127a86.5 85.5 0 1 0 173 0a86.5 85.5 0 1 0-173 0M364 127a46.5 48.5 0 1 0 93 0a46.5 48.5 0 1 0-93 0" />
          <path d="M501 87H538L559 165L583 87H618L642 165L664 87H701L663 206H624L601 133L578 206H538ZM711 87H744V99Q755 83 777 83Q820 83 820 131V206H786V136C786 107 745 107 745 138V206H711ZM837 87H871V206H837Z" />
          <rect x="836" y="38" width="36" height="36" rx="14" />
          <path d="M883 146a62 63 0 1 0 124 0a62 63 0 1 0-124 0M918 146a27 31 0 1 0 54 0a27 31 0 1 0-54 0" />
        </g>
      )}
    </svg>
  );
}
export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <Link
      to="/"
      aria-label="Ownio home"
      className={compact ? "brand compact" : "brand"}
    >
      <Logo compact={compact} />
    </Link>
  );
}
