import can
import threading
import time
from udsoncan.connections import SyncAioIsotpConnection
from udsoncan.client import Client
import udsoncan.exceptions  # 导入异常处理模块
from udsoncan.configs import default_client_config  # 导入默认配置

# ----------------------------------------------------------------------------------------------------------------------
# 接收线程：监听所有 CAN 消息（含请求和响应，方便全局观察）
# ----------------------------------------------------------------------------------------------------------------------
def can_bus_receiver():
    can_bus = can.interface.Bus(
        channel="test",
        interface="virtual",
        bitrate=500000
    )
    '''
    print("📻 接收线程已启动，开始监听所有 CAN 消息...")
    '''

    start_time = time.time()
    while time.time() - start_time < 15:
        rec_data = can_bus.recv(timeout=1.0)
        if rec_data is not None:
            rec_timestamp = rec_data.timestamp
            can_id = f"0x{rec_data.arbitration_id:X}"
            dlc = rec_data.dlc
            data = " ".join(f"{byte:02X}" for byte in rec_data.data)
            frame_type = "Data" if not rec_data.is_remote_frame else "Remote"
            direction = "→ 诊断请求" if rec_data.arbitration_id == 0x7E0 else "← ECU 响应" if rec_data.arbitration_id == 0x7E8 else "其他消息"
            print(f"\n{rec_timestamp:.6f}  {can_id:<6} [{dlc}]  {data}  ({frame_type} Frame)  {direction}")
    else:
        print("\n❌ 15 秒内未收到任何消息")
    can_bus.shutdown()

# ----------------------------------------------------------------------------------------------------------------------
# 模拟 ECU 线程：接收请求→解析→返回正响应（核心：给诊断仪发响应）
# ----------------------------------------------------------------------------------------------------------------------
def mock_ecu():
    ecu_bus = can.interface.Bus(
        channel="test",
        interface="virtual",
        bitrate=500000
    )
    ECU_PHYSICAL_ID = 0x7E0  # 诊断仪请求 ID
    ECU_RESPONSE_ID = 0x7E8  # ECU 响应 ID
    print(f"\n🤖 模拟 ECU 已启动，监听 ID={hex(ECU_PHYSICAL_ID)} 的诊断请求...")

    while True:
        can_frame = ecu_bus.recv(timeout=1.0)
        if can_frame is None:
            continue

        # CAN ID 过滤：只处理发给自己的请求
        if can_frame.arbitration_id != ECU_PHYSICAL_ID:
            continue
        print(f"🤖 ECU 收到诊断请求：数据={list(can_frame.data)}")

        # 解析 ISO-TP 单帧 + UDS 数据
        frame_data = list(can_frame.data)
        #if len(frame_data) < 2 or (frame_data[0] & 0xF0) != 0x00:
        #    print(f"🤖 ECU 丢弃无效帧：非 ISO-TP 单帧")
        #    continue
        uds_data_len = frame_data[0] & 0x0F
        uds_raw_data = frame_data[1:1+uds_data_len]
        print(f"🤖 ECU 解析 UDS 数据：{list(uds_raw_data)}")

        # 处理 UDS 切换会话服务（0x10），返回正响应
        if len(uds_raw_data) >= 2 and uds_raw_data[0] == 0x10:
            # -------------------------- 关键修复：补全 4 字节 UDS 正响应 --------------------------
            # 格式：[0x50（正响应ID）, 会话等级, P2超时（10ms单位）, P2*超时（1s单位）]
            # 示例取值：P2=100ms（0x0A=10 → 10*10ms=100ms），P2*=5s（0x05=5 → 5*1s=5s）
            session_level = uds_raw_data[1] & 0x0F
            print(f"🤖 ECU 切换到诊断会话等级 {session_level}，返回正响应")

            # 构造 UDS 正响应（0x10+0x40=0x50，确认会话等级）
            # 1. 构造 5 字节 UDS 响应（2013+ 协议要求）
            uds_response = [
                0x50,  # 正响应 ID（0x10 + 0x40）
                0x03,
                0x64, 0x00,  # P2 超时=100ms（大端序 0x0064）
                0x32, 0x22  # P2* 超时=500ms（大端序 0x0032）
            ]
            # ISO-TP 单帧封装（0x02=单帧+数据长度2）
            isotp_header = 0x06
            isotp_response = [isotp_header] + uds_response  # 正确格式：[0x05, 0x50, 0x00, 0x64, 0x00, 0x32]（6字节）
            # 发送响应帧
            response_frame = can.Message(
                arbitration_id=ECU_RESPONSE_ID,
                data=isotp_response,
                dlc=len(isotp_response),
                is_remote_frame=False,
                is_extended_id=False
            )
            ecu_bus.send(response_frame)
            print(f"🤖 ECU 发送正响应：数据={isotp_response}")
        elif len(uds_raw_data) >= 2 and uds_raw_data[0] == 0x11:
            print(f"🤖 ECU 切换到ECU复位REST::type {uds_raw_data[1]}，返回正响应")
            uds_response = [
                0x51,  # 正响应 ID（0x11 + 0x40）
                0x01,
                0x22
            ]
            isotp_header = 0x03
            isotp_response = [isotp_header] + uds_response
            # 发送响应帧
            response_frame = can.Message(
                arbitration_id=ECU_RESPONSE_ID,
                data=isotp_response,
                dlc=len(isotp_response),
                is_remote_frame=False,
                is_extended_id=False
            )
            ecu_bus.send(response_frame)
            print(f"🤖 ECU 发送正响应：数据={isotp_response}")
        elif len(uds_raw_data) >= 2 and uds_raw_data[0] == 0x19:
            print(f"🤖 ECU DTC 读取::type {uds_raw_data[1]}，返回正响应")
            uds_response = [
                0x59,  # 正响应 ID（0x19 + 0x40）
                0x0a,  # 子功能
                0x00,  # 下面是4个数据
                0x00,
                0x01,
                0x02
            ]
            isotp_header = [0x10,0x0C]
            isotp_response = isotp_header + uds_response
            # 发送响应帧
            response_frame = can.Message(
                arbitration_id=ECU_RESPONSE_ID,
                data=isotp_response,
                dlc=len(isotp_response),
                is_remote_frame=False,
                is_extended_id=False
            )
            ecu_bus.send(response_frame)

            '''
            10 代表多帧，首帧是包含长度的，看情况占用 1-7字节 位置
            20 代表 是连续帧
            1763116408.070853  0x7E0  [3]  30 10 00  (Data Frame)  → 诊断请求
            30 代表流控帧 ，10 代表可以发10帧报文 80字节  00 代表帧间隔
            '''
        elif len(frame_data) >= 2 and frame_data[0] == 0x30:
            print(f"🤖 流控帧::type {frame_data[0]}：：：：{frame_data[1]}，流控帧")
            uds_response = [
                0x00, # 下面是 6个数据
                0x01,
                0x03,
                0x00,
                0x04,
                0x00
            ]
            isotp_header = [0x21]
            isotp_response = isotp_header + uds_response
            # 发送响应帧
            response_frame = can.Message(
                arbitration_id=ECU_RESPONSE_ID,
                data=isotp_response,
                dlc=len(isotp_response),
                is_remote_frame=False,
                is_extended_id=False
            )
            ecu_bus.send(response_frame)


    ecu_bus.shutdown()

# ----------------------------------------------------------------------------------------------------------------------
# 诊断仪线程：发送 UDS 请求 + 接收 ECU 响应 + 打印响应
# ----------------------------------------------------------------------------------------------------------------------
def can_sender():
    time.sleep(2)  # 等待 ECU 和接收线程启动

    # 配置 ISO-TP 连接（诊断仪的收发 ID 对应 ECU）
    conn = SyncAioIsotpConnection(
        interface="virtual",
        channel="test",
        bitrate=500000,
        rx_id=0x7E8,  # 诊断仪接收响应的 ID（ECU 发送的响应 ID）
        tx_id=0x7E0,  # 诊断仪发送请求的 ID
        isotp_options={"stmin": 0, "blocksize": 8}
    )

    # 关键：修改默认配置，将 P2 超时设置为 3 秒（覆盖默认 1 秒）
    config = default_client_config.copy()
    config['p2_timeout'] = 10.0  # P2 超时=3秒
    config['p2_star_timeout'] = 10.0  # 长服务超时=5秒
    try:
        # 发送 UDS 请求 + 接收响应（with 块管理 client 生命周期）
        with Client(conn, request_timeout=10.0,config=config) as client:
            '''
           
            print("\n📤 诊断仪发送 UDS 请求：切换到扩展诊断会话（0x10 服务，等级 3）")
            # 发送请求并等待响应（hudsoncan 自动接收并解析响应）
            response:udsoncan.Response.Response = client.change_session(3)  # 无 suppress，会等待正响应
            print(f"response:::类型：：{type(response)}")
            # 打印诊断仪收到的响应（两种格式：原始 CAN 数据 + 解析后的 UDS 含义）
            print("\n🎉 诊断仪收到 ECU 正响应：")
            # 1. 打印原始 ISO-TP 响应数据（CAN 总线上的原始帧数据）
            print(f"  - 原始 CAN 响应：ID=0x7E8，数据=[{', '.join(f'{byte:02X}' for byte in response.original_payload)}]")
            # 2. 打印解析后的 UDS 响应含义
            print(f"  - UDS 服务：正响应（0x50 = 0x10 + 0x40）")

            print(f"******************************************************************************************************")
            print(f"**********************************ECU-物理地址OX7e0-uds-sid-0x11****************************************")
            print(f"*******************************************************************************************************")
            print("\n📤 诊断仪发送 UDS 请求：ecu复位（0x11 服务）")
            response:udsoncan.Response.Response = client.ecu_reset(1)
            # 1. 打印原始 ISO-TP 响应数据（CAN 总线上的原始帧数据）
            print(f"  - 原始 CAN 响应：ID=0x7E8，数据=[{', '.join(f'{byte:02X}' for byte in response.original_payload)}]")

            '''
            print(f"******************************************************************************************************")
            print(f"**********************************ECU-物理地址OX7e0-uds-sid-0x19****************************************")
            print(f"*******************************************************************************************************")
            print("\n📤 诊断仪发送 UDS 请求：DTC读取（0x19 服务）")
            response: udsoncan.Response.Response = client.get_supported_dtc()


    except udsoncan.exceptions.TimeoutException:
        print("\n❌ 诊断仪发送请求后，未收到 ECU 响应（超时）")
    except Exception as e:
        print(f"\n❌ 诊断仪通信异常：{str(e)}")


# --------------------------
# 启动所有线程
# --------------------------
if __name__ == '__main__':
    print("📢 程序启动：诊断仪（发送+接收响应）+ ECU（响应）+ 全局监听...")
    threads = [
        threading.Thread(target=can_bus_receiver, daemon=True),
        threading.Thread(target=mock_ecu, daemon=True),
        threading.Thread(target=can_sender, daemon=True)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=1500)  # 15 秒后自动结束
    print("\n📝 程序结束")
