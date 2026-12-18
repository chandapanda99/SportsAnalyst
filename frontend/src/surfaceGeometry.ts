import {FOOTBALL_SPECS, BASKETBALL_SPECS, SOCCER_SPECS} from '@sportsdataverse/sporty/specs';
const yard = (value: number) => Math.round(value * 36) / 36; // specs round repeating yard fractions
export const footballWidth = yard(FOOTBALL_SPECS.nfl.field_width);
export const footballHash = (college = false) => yard((footballWidth - FOOTBALL_SPECS[college ? 'ncaa' : 'nfl'].inbound_hashmark_separation) / 2);
export const nbaCourt = BASKETBALL_SPECS.nba;
/** Half-court lines in feet from the baseline, by league: college games use the NCAA court (22' 1¾" arc, 12' lane). */
export function halfCourt(sport = 'nba') {
  const spec = ['mbb', 'wbb'].includes(sport) ? BASKETBALL_SPECS.ncaa : nbaCourt;
  const arc = spec.basket_center_to_three_point_arc[0];
  const corner = spec.basket_center_to_corner_three[0];
  const center = spec.court_width / 2;
  return {
    laneX: center - spec.lane_width[0] / 2, laneWidth: spec.lane_width[0], laneLength: spec.lane_length[0],
    freeThrowRadius: spec.free_throw_circle_radius, arcRadius: arc,
    cornerLeft: center - corner, cornerRight: center + corner,
    arcY: spec.basket_center_to_baseline + Math.sqrt(arc ** 2 - corner ** 2),
    basketY: spec.basket_center_to_baseline, rimRadius: spec.basket_ring_inner_radius,
  };
}
export const soccerPitch = {...SOCCER_SPECS.fifa, pitch_length: 105, pitch_width: 68};
/** Explicit center-origin provider frame to our existing baseline-origin half court. */
export function nbaCenterToTablet(x: number, y: number) {
  return {x: nbaCourt.court_width / 2 - y, y: nbaCourt.court_length / 2 - nbaCourt.basket_center_to_baseline - x};
}
