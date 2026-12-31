import Skeleton, { Bone } from "../components/Skeleton";
import { errText, rowBtn } from "./mcpShared";

/** What a Settings list shows before it has rows: the load error with a retry, else a skeleton. */
export default function ListState({
  error,
  label,
  onRetry,
  testId,
  retryTestId,
}: {
  error: string | null;
  label: string;
  onRetry: () => void;
  testId?: string;
  retryTestId?: string;
}) {
  return error !== null ? (
    <div role="alert" data-testid={testId} style={{ ...errText, display: "flex", flexDirection: "column", gap: 8, alignItems: "flex-start" }}>
      <span>{error}</span>
      <button type="button" style={rowBtn} className="coarse-tap" data-testid={retryTestId} onClick={onRetry}>
        Try again
      </button>
    </div>
  ) : (
    <Skeleton label={label} style={{ display: "grid", gap: 10 }}>
      <Bone w="70%" h={14} />
      <Bone w="55%" h={14} />
      <Bone w="62%" h={14} />
    </Skeleton>
  );
}
