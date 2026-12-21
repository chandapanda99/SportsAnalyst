/** Basketball tabs share the NBA engine's screens: game segments, possessions, the court loader and end-year seasons. */
export const BASKETBALL_SPORTS = ['nba', 'mbb', 'wbb'];
/** College basketball tabs pick a school by conference and key teams by ESPN team id. */
export const COLLEGE_BASKETBALL_SPORTS = ['mbb', 'wbb'];

export const isBasketball = (sport: string | null | undefined) => BASKETBALL_SPORTS.includes(sport ?? '');
export const isCollegeBasketball = (sport: string | null | undefined) => COLLEGE_BASKETBALL_SPORTS.includes(sport ?? '');

/** The league name used in control labels ("NBA teams", "college teams"). */
export const leagueName = (sport: string) => isCollegeBasketball(sport) ? 'college' : sport.toUpperCase();
