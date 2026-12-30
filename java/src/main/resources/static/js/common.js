// 公共：axios 配置 + 登录态工具
const API = "";  // 同源，后端 Spring Boot 直接服务静态页

axios.defaults.baseURL = API;
axios.defaults.timeout = 10000;

// 请求拦截：带 token
axios.interceptors.request.use(config => {
  const token = sessionStorage.getItem("token");
  if (token) config.headers["Authorization"] = "Bearer " + token;
  return config;
});

// 响应拦截：统一处理
axios.interceptors.response.use(
  resp => {
    const data = resp.data;
    if (data && data.success === false) {
      return Promise.reject(new Error(data.errorMsg || data.message || "操作失败"));
    }
    return data;
  },
  err => {
    if (err.response && err.response.status === 401) {
      sessionStorage.removeItem("token");
      location.href = "/login.html";
      return Promise.reject(new Error("请先登录"));
    }
    return Promise.reject(err);
  }
);

// 登录态工具
const Auth = {
  token() { return sessionStorage.getItem("token"); },
  role() { return sessionStorage.getItem("role") || "consumer"; },
  isLoggedIn() { return !!this.token(); },
  isAdmin() { return this.role() === "admin"; },
  /**
   * 部门成员（文档域操作角色）：department_member / admin。
   * 文档管理（上传/维护本部门）与 AI 只读视图按此判断。
   */
  isMember() { return this.role() === "department_member" || this.role() === "admin"; },
  /**
   * @deprecated 电商订单域遗留：operator 角色已废止（更名 department_member，不继承订单全量特权），
   * 实际仅 admin 命中。订单域"全部订单"视图仍用它，避免误给部门成员订单运营权限。
   */
  isOperator() { return this.role() === "operator" || this.role() === "admin"; },
  logout() { sessionStorage.clear(); location.href = "/login.html"; }
};
