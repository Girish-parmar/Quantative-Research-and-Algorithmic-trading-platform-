import type { Schemas } from "../../shared/api";

export type Method = Schemas["quantdesk__ml__models__Method"];
export const METHODS: Record<Method, string> = {
  dummy: "Dummy (always the same answer)", logistic: "Logistic regression", forest: "Random forest", boosting: "Boosted trees", forward: "Small neural network", lstm: "LSTM network",
  transformer: "Transformer network", dqn: "Agent that learns by trying (DQN)", ppo: "Agent that learns by trying (PPO)",
};
