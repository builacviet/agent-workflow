import {
  KANBAN_COLUMNS,
  canReopenTask,
  getStatusStyle,
  isBlockedStatus,
  mapStatusToColumn,
} from './status.ts';

function assertEqual<T>(actual: T, expected: T, message: string): void {
  if (actual !== expected) {
    throw new Error(
      `${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`,
    );
  }
}

function assertDeepEqual<T>(actual: T, expected: T, message: string): void {
  const actualJson = JSON.stringify(actual);
  const expectedJson = JSON.stringify(expected);
  if (actualJson !== expectedJson) {
    throw new Error(`${message}: expected ${expectedJson}, got ${actualJson}`);
  }
}

export function runStatusUnitTests(): number {
  let passed = 0;

  // 1. 8-column Kanban layout order
  assertDeepEqual(
    KANBAN_COLUMNS.map((c) => c.id),
    [
      'DRAFT',
      'QUEUED',
      'READY',
      'IN_PROGRESS',
      'IN_REVIEW',
      'APPROVED',
      'BLOCKED',
      'MERGED',
    ],
    'KANBAN_COLUMNS must define 8 columns in exact workflow order',
  );
  passed += 1;

  // 2. mapStatusToColumn mappings (positive, negative/CANCELLED, normalization)
  const expectedColumnMappings: Array<[string, string | null]> = [
    ['DRAFT', 'DRAFT'],
    ['QUEUED', 'QUEUED'],
    ['AWAITING_HANDOFF', 'READY'],
    ['READY', 'READY'],
    [' ready ', 'READY'],
    ['IN_PROGRESS', 'IN_PROGRESS'],
    ['CHANGES_REQUESTED', 'IN_PROGRESS'],
    ['READY_IN_REVIEW', 'IN_REVIEW'],
    ['IN_REVIEW', 'IN_REVIEW'],
    ['REVIEWING', 'IN_REVIEW'],
    ['APPROVED', 'APPROVED'],
    ['BLOCKED', 'BLOCKED'],
    ['PRE_PUBLISH_BLOCKED', 'BLOCKED'],
    ['ESCALATED', 'BLOCKED'],
    ['MERGED', 'MERGED'],
    ['CANCELLED', null],
    ['UNKNOWN_STATUS', 'READY'],
  ];

  for (const [status, expected] of expectedColumnMappings) {
    assertEqual(
      mapStatusToColumn(status),
      expected,
      `mapStatusToColumn(${JSON.stringify(status)})`,
    );
    passed += 1;
  }

  // 3. Badge labels and colors for READY, IN_PROGRESS, BLOCKED, ESCALATED
  const readyStyle = getStatusStyle('ready');
  assertEqual(readyStyle.label, 'READY', 'READY label');
  assertEqual(readyStyle.dotColor, 'bg-sky-500', 'READY dotColor');

  const inProgressStyle = getStatusStyle('IN_PROGRESS');
  assertEqual(inProgressStyle.label, 'IN_PROGRESS', 'IN_PROGRESS label');
  assertEqual(
    inProgressStyle.dotColor,
    'bg-indigo-500',
    'IN_PROGRESS dotColor',
  );

  const blockedStyle = getStatusStyle('BLOCKED');
  assertEqual(blockedStyle.label, 'BLOCKED', 'BLOCKED label');
  assertEqual(blockedStyle.dotColor, 'bg-red-500', 'BLOCKED dotColor');

  const escalatedStyle = getStatusStyle('ESCALATED');
  assertEqual(escalatedStyle.label, 'ESCALATED', 'ESCALATED label');
  assertEqual(escalatedStyle.dotColor, 'bg-orange-500', 'ESCALATED dotColor');
  passed += 4;

  // 4. isBlockedStatus & canReopenTask
  assertEqual(isBlockedStatus('BLOCKED'), true, 'BLOCKED is blocked');
  assertEqual(isBlockedStatus('ESCALATED'), true, 'ESCALATED is blocked');
  assertEqual(isBlockedStatus('READY'), false, 'READY is not blocked');

  assertEqual(canReopenTask('BLOCKED', 2, 2), true, 'BLOCKED can reopen');
  assertEqual(
    canReopenTask('PRE_PUBLISH_BLOCKED', 0, 2),
    true,
    'PRE_PUBLISH_BLOCKED can reopen',
  );
  assertEqual(
    canReopenTask('ESCALATED', 0, 2),
    true,
    'ESCALATED with 0/2 rounds can reopen',
  );
  assertEqual(
    canReopenTask('ESCALATED', 1, 2),
    true,
    'ESCALATED with 1/2 rounds can reopen',
  );
  assertEqual(
    canReopenTask('ESCALATED', 2, 2),
    false,
    'ESCALATED with 2/2 rounds cannot reopen',
  );
  assertEqual(canReopenTask('DRAFT', 0, 2), false, 'DRAFT cannot reopen');
  assertEqual(canReopenTask('MERGED', 0, 2), false, 'MERGED cannot reopen');
  passed += 10;

  return passed;
}

const totalPassed = runStatusUnitTests();
console.log(`status.test.ts: ${totalPassed} assertions passed`);
