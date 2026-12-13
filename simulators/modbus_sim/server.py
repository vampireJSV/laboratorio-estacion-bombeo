"""Simulador de un PLC con Modbus TCP (dispositivo ``modbus-plc``).

Expone el mapa de registros descrito en ``registers.py`` con la API nativa
``SimDevice`` de pymodbus (las clases ``ModbusDeviceContext`` y
``ModbusSequentialDataBlock`` están obsoletas y desaparecen en la v4).

Diseño: un bucle propio avanza la planta y mantiene una *imagen* de los cuatro
bloques de registros. El callback ``action`` de pymodbus copia la imagen a la
respuesta en cada lectura y vuelca en la imagen lo que escribe el cliente.

Solo responde al identificador de unidad ``MODBUS_UNIT_ID`` (por defecto 1).
"""

from __future__ import annotations

import asyncio
import logging
import os

from pymodbus.server import StartAsyncTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from common import plant as plant_mod
from common.plant import Plant
from modbus_sim import registers as r

log = logging.getLogger("modbus-plc")

HOST = os.getenv("MODBUS_HOST", "0.0.0.0")
PORT = int(os.getenv("MODBUS_PORT", "502"))
UNIT_ID = int(os.getenv("MODBUS_UNIT_ID", "1"))
TICK_S = float(os.getenv("SIM_TICK_SECONDS", "0.5"))
TIME_SCALE = float(os.getenv("SIM_TIME_SCALE", "60"))  # 1 s real = TIME_SCALE s simulados
SEED = int(os.getenv("MODBUS_SEED", "1"))

# Código de función -> bloque. Lecturas y escrituras de una misma tabla comparten bloque.
_FC_TO_BLOCK = {1: "coils", 5: "coils", 15: "coils", 2: "discrete", 4: "input"}
_FC_TO_BLOCK.update({fc: "holding" for fc in (3, 6, 16, 22, 23)})


class RegisterImage:
    """Copia en memoria de las cuatro tablas del PLC. Una sola corrutina a la vez la toca."""

    def __init__(self, plant: Plant) -> None:
        self.coils = [1, 0]  # auto_mode, manual_pump_cmd
        self.discrete = [0]  # pump_running
        self.holding = [r.encode_u16(plant.setpoint, r.SCALE_SETPOINT)]  # setpoint
        self.input = [0] * r.IR_COUNT

    def block(self, name: str) -> list[int]:
        return getattr(self, name)


def build_device(image: RegisterImage) -> SimDevice:
    async def action(function_code, start_address, address, count, current_registers, set_values):  # noqa: ANN001
        name = _FC_TO_BLOCK.get(function_code)
        if name is None:
            return None
        block = image.block(name)

        if name in ("coils", "discrete"):
            # En bloques separados, pymodbus guarda los bits empaquetados en palabras de
            # 16 bits (bit 0 = menos significativo) y ``set_values`` trae un booleano por bit.
            if set_values is not None:
                for i, value in enumerate(set_values):
                    if 0 <= address + i < len(block):  # escrituras fuera del mapa se ignoran
                        block[address + i] = int(bool(value))
            current_registers[0] = sum(bit << i for i, bit in enumerate(block))
            return None

        if set_values is not None:
            if name == "holding":
                # Consigna: se satura aquí para que ningún cliente lea un valor fuera de límites.
                for i, raw in enumerate(set_values):
                    if address + i == r.HR_SETPOINT:
                        limited = plant_mod.clamp_setpoint(r.decode_u16(raw, r.SCALE_SETPOINT))
                        set_values[i] = r.encode_u16(limited, r.SCALE_SETPOINT)
            offset = address - start_address
            for i, value in enumerate(set_values):
                if 0 <= offset + i < len(block):
                    block[offset + i] = int(value)
        # Reflejar siempre la imagen viva en la respuesta (también tras una escritura).
        for i, value in enumerate(block):
            current_registers[i] = value
        return None

    coils = [SimData(0, values=[True, False], datatype=DataType.BITS)]
    discrete = [SimData(0, values=[False], datatype=DataType.BITS)]
    holding = [SimData(0, values=image.holding[0], datatype=DataType.REGISTERS)]
    inputs = [SimData(0, count=r.IR_COUNT, values=0, datatype=DataType.REGISTERS, readonly=True)]
    return SimDevice(id=UNIT_ID, simdata=(coils, discrete, holding, inputs), action=action)


async def plant_loop(image: RegisterImage, plant: Plant) -> None:
    while True:
        plant.auto_mode = bool(image.coils[r.COIL_AUTO_MODE])
        plant.manual_pump_cmd = bool(image.coils[r.COIL_MANUAL_PUMP_CMD])
        plant.set_setpoint(r.decode_u16(image.holding[r.HR_SETPOINT], r.SCALE_SETPOINT))

        snap = plant.step(TICK_S * TIME_SCALE)

        image.discrete[r.DI_PUMP_RUNNING] = int(snap.pump_running)
        image.input[:] = r.encode_input_registers(snap.level, snap.pressure, snap.temperature, snap.flow_in)
        await asyncio.sleep(TICK_S)


async def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    plant = Plant(seed=SEED)
    image = RegisterImage(plant)
    device = build_device(image)
    loop_task = asyncio.create_task(plant_loop(image, plant))
    log.info("Modbus TCP en %s:%d, unit id %d, escala de tiempo x%g", HOST, PORT, UNIT_ID, TIME_SCALE)
    try:
        await StartAsyncTcpServer(context=device, address=(HOST, PORT))
    finally:
        loop_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
