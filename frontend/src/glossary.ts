/** Plain-language meanings of the terms and abbreviations used in game views and reports. */
export const FOOTBALL = {
  epa: 'Expected points added: how much this play changed the points the offense could expect to score. Above zero helped the offense; below zero helped the defense.',
  wpa: 'Win probability added: how many percentage points this play moved the offense’s chance of winning.',
  wp: 'Win probability: the model’s chance that the offense wins, from the score, time and field position.',
  airYards: 'How far the ball traveled past the line of scrimmage in the air, before the catch.',
  yac: 'Yards after catch: yards the receiver gained after catching the ball.',
  ttt: 'Time to throw: seconds from the snap until the quarterback released the ball.',
  box: 'Defenders lined up close to the line of scrimmage, between the tackles. More of them usually means the defense expects a run.',
  rushers: 'Defenders who chased the quarterback instead of dropping into coverage.',
  blitzers: 'Pass rushers who do not normally rush, such as linebackers and defensive backs.',
  personnel: 'How many players of each position were on the field, such as 1 back, 1 tight end and 3 wide receivers.',
  formation: 'Where the offense lined up around the quarterback before the snap.',
  alignment: 'Which side the ball was placed on, and where the quarterback and backs stood.',
  playDesign: 'Tactics charted for this play, such as motion, play action (a fake handoff), RPO (a run-pass option) or a screen.',
  pressure: 'Whether defenders disrupted the quarterback before the throw. Clean means they did not.',
  coverage: 'How the defense covered receivers, and which receiver in the quarterback’s order got the throw.',
  target: 'The route the intended receiver ran, and whether the pass could be caught.',
  movement: 'Direction and depth of the throw or run.',
  gameImpact: 'EPA is the change in expected points. WPA is the change in win probability. WP is the offense’s win probability.'
};

export const FOOTBALL_SOURCES: Record<string, string> = {
  PBP: 'From the play-by-play record.',
  PART: 'From published participation data: who was on the field.',
  FTN: 'From FTN charting: people who watched the play and tagged it.',
  'PART/FTN': 'From participation data and FTN charting.',
  'PBP/FTN': 'From the play-by-play record and FTN charting.'
};

export const BASKETBALL: Record<string, string> = {
  MIN: 'Minutes played',
  PTS: 'Points scored',
  FG: 'Field goals: made–attempted, from two and three',
  '3PT': 'Three-point shots: made–attempted',
  FT: 'Free throws: made–attempted',
  REB: 'Rebounds',
  AST: 'Assists',
  STL: 'Steals',
  BLK: 'Blocked shots',
  TOV: 'Turnovers',
  '+/-': 'Plus-minus: the team’s points minus the opponent’s while this player was on the floor',
  bonus: '1-and-1 gives a second free throw only if the first goes in. Double bonus gives two free throws. Teams reach them as the opponent’s fouls add up.',
  evidence: 'The number this play was picked for in the report, such as the points it produced.'
};

export const SOCCER = {
  xg: 'Expected goals: the chance that a shot like this one is scored, from 0 to 1.',
  xgot: 'Expected goals on target: the chance of scoring once it is known where the shot was heading. Shots off target have none.',
  xt: 'Expected threat: how much this action raised the chance of scoring soon after.',
  possession: 'The number the data source gave this spell of possession.'
};
