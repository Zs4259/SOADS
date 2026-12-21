import { Button, Result } from "antd";
import { Link } from "react-router-dom";

export function NotFound() {
  return (
    <Result
      status="404"
      title="页面不存在"
      subTitle="你访问的路径不存在，可能模块已被移除或链接有误。"
      extra={[
        <Link key="home" to="/">
          <Button type="primary">返回首页</Button>
        </Link>,
        <Link key="alerts" to="/alerts">
          <Button>告警中心</Button>
        </Link>,
      ]}
    />
  );
}
