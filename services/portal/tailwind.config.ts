import type { Config } from "tailwindcss";

/** 设计 token（frontend-design 技能两遍法定稿）：
 *  纸/卡/墨/雾/规线 + 唯一工作色深青（brand）。
 *  账本式细规线承载结构，状态色只表状态，mono 只给真代码。 */
const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        paper: "#F5F7F6", // 冷调纸灰页面底（非奶油）
        card: "#FFFFFF",
        ink: "#17211F", // 主文本：极淡青调墨色
        fog: {
          600: "#5C6663", // 次级文本
          400: "#98A2A0", // 弱提示文本
        },
        rule: {
          DEFAULT: "#E3E7E5", // 账本细规线
          strong: "#C9D0CE", // 输入框/强分隔
        },
        brand: {
          50: "#E8F2F0", // 洗色（hover/选中底）
          200: "#BFDAD5",
          600: "#16645A", // 唯一工作色：主按钮/激活/链接
          700: "#0F4C44", // hover
        },
      },
      boxShadow: {
        card: "0 1px 2px rgba(23, 33, 31, 0.04)", // 卡片唯一阴影：极浅一层
      },
    },
  },
  plugins: [],
};

export default config;
