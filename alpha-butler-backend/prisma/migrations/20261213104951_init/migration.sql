-- CreateEnum
CREATE TYPE "RoomStatus" AS ENUM ('OCCUPIED', 'DIRTY', 'READY');

-- CreateEnum
CREATE TYPE "StaffRole" AS ENUM ('ATTENDANT', 'SUPERVISOR');

-- CreateEnum
CREATE TYPE "TaskKind" AS ENUM ('CLEANING', 'GUEST_REQUEST');

-- CreateEnum
CREATE TYPE "GuestActionType" AS ENUM ('TASK', 'NOTE', 'SKIP_CLEAN');

-- CreateEnum
CREATE TYPE "ReviewStatus" AS ENUM ('AUTO_APPROVED', 'NEEDS_REVIEW', 'APPROVED', 'DISMISSED');

-- CreateEnum
CREATE TYPE "BookingEventType" AS ENUM ('CHECKIN', 'CHECKOUT');

-- CreateEnum
CREATE TYPE "EventProcessingStatus" AS ENUM ('APPLIED', 'IGNORED_DUPLICATE', 'IGNORED_STALE');

-- CreateTable
CREATE TABLE "Room" (
    "id" TEXT NOT NULL,
    "number" TEXT NOT NULL,
    "floor" INTEGER NOT NULL,
    "status" "RoomStatus" NOT NULL DEFAULT 'READY',
    "isArrivingToday" BOOLEAN NOT NULL DEFAULT false,
    "assignedToId" TEXT,
    "lastBookingEventAt" TIMESTAMP(3),
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "updatedAt" TIMESTAMP(3) NOT NULL,

    CONSTRAINT "Room_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "Staff" (
    "id" TEXT NOT NULL,
    "name" TEXT NOT NULL,
    "role" "StaffRole" NOT NULL,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "Staff_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "Task" (
    "id" TEXT NOT NULL,
    "roomId" TEXT NOT NULL,
    "kind" "TaskKind" NOT NULL,
    "title" TEXT NOT NULL,
    "isComplete" BOOLEAN NOT NULL DEFAULT false,
    "sourceGuestRequestId" TEXT,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "completedAt" TIMESTAMP(3),

    CONSTRAINT "Task_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "GuestRequest" (
    "id" TEXT NOT NULL,
    "roomId" TEXT,
    "rawMessage" TEXT NOT NULL,
    "actionType" "GuestActionType" NOT NULL,
    "confidence" DOUBLE PRECISION NOT NULL,
    "status" "ReviewStatus" NOT NULL,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "resolvedAt" TIMESTAMP(3),

    CONSTRAINT "GuestRequest_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "BookingEvent" (
    "id" TEXT NOT NULL,
    "externalEventId" TEXT NOT NULL,
    "type" "BookingEventType" NOT NULL,
    "roomNumber" TEXT NOT NULL,
    "occurredAt" TIMESTAMP(3) NOT NULL,
    "receivedAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "status" "EventProcessingStatus" NOT NULL,

    CONSTRAINT "BookingEvent_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE UNIQUE INDEX "Room_number_key" ON "Room"("number");

-- CreateIndex
CREATE INDEX "Room_number_idx" ON "Room"("number");

-- CreateIndex
CREATE UNIQUE INDEX "BookingEvent_externalEventId_key" ON "BookingEvent"("externalEventId");

-- AddForeignKey
ALTER TABLE "Room" ADD CONSTRAINT "Room_assignedToId_fkey" FOREIGN KEY ("assignedToId") REFERENCES "Staff"("id") ON DELETE SET NULL ON UPDATE CASCADE;

-- AddForeignKey
ALTER TABLE "Task" ADD CONSTRAINT "Task_roomId_fkey" FOREIGN KEY ("roomId") REFERENCES "Room"("id") ON DELETE CASCADE ON UPDATE CASCADE;

-- AddForeignKey
ALTER TABLE "Task" ADD CONSTRAINT "Task_sourceGuestRequestId_fkey" FOREIGN KEY ("sourceGuestRequestId") REFERENCES "GuestRequest"("id") ON DELETE SET NULL ON UPDATE CASCADE;

-- AddForeignKey
ALTER TABLE "GuestRequest" ADD CONSTRAINT "GuestRequest_roomId_fkey" FOREIGN KEY ("roomId") REFERENCES "Room"("id") ON DELETE SET NULL ON UPDATE CASCADE;
