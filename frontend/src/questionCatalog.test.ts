import {expect, it} from 'vitest';
import {questionBanks, supplementalQuestionBanks} from './questionCatalog';

it('offers NBA player defense and published-season questions', () => {
  const defense = [...questionBanks.nba.player.defense, ...supplementalQuestionBanks.nba.player.defense];
  expect(defense.join(' ')).toMatch(/per 36 minutes/);
  expect(defense.join(' ')).toMatch(/personal fouls/);
  expect(defense.join(' ')).toMatch(/units this player was on the floor with/);
  for (const type of ['team', 'player'] as const) {
    const published = questionBanks.nba[type].published;
    expect(published.length).toBeGreaterThanOrEqual(3);
    expect(published.every((question) => question.includes('published') && question.endsWith('?'))).toBe(true);
  }
});

it('asks NBA team questions about possession outcomes and opponent-adjusted ratings', () => {
  const offense = supplementalQuestionBanks.nba.team.offense.join(' ');
  expect(offense).toMatch(/share of possessions ending in a score/);
  expect(offense).toMatch(/estimated without the game itself/);
  const defense = supplementalQuestionBanks.nba.team.defense.join(' ');
  expect(defense).toMatch(/transition or second-chance possessions/);
  for (const bank of [questionBanks, supplementalQuestionBanks]) {
    for (const questions of Object.values(bank.nba.player)) {
      expect(new Set(questions).size).toBe(questions.length);
    }
  }
});
