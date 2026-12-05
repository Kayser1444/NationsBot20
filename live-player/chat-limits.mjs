export const chatLimitMaximums = Object.freeze({
  tabonyDailyQuestions: 50,
  sharedDailyQuestions: 200,
  sharedDailyApiRequests: 1200,
  followUpMinutes: 100,
  maxPendingChat: 10,
  maxChatLineCharacters: 255,
});

export function validateChatLimits(input) {
  return Object.fromEntries(Object.entries(chatLimitMaximums).map(([name, maximum]) => {
    const value = input?.[name];
    const minimum = name === 'maxChatLineCharacters' ? 1 : 0;
    if (!Number.isInteger(value) || value < minimum || value > maximum) {
      throw new RangeError('Each chat limit must be a whole number within its displayed range.');
    }
    return [name, value];
  }));
}
